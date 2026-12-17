import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import unescape
from urllib.parse import urldefrag, urljoin, urlparse

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

st.set_page_config(page_title="Image Alt Tag Checker", page_icon="🖼️", layout="wide")

GENERIC = {"image", "img", "photo", "picture", "pic", "graphic", "banner", "logo", "icon", "untitled"}
FILE_LIKE = re.compile(r"\.(jpe?g|png|gif|webp|svg|avif|bmp)$|^(img|dsc|image)[-_ ]?\d+", re.I)
SKIP_EXT = re.compile(r"\.(jpe?g|png|gif|webp|svg|avif|pdf|zip|mp4|mp3|css|js|xml|ico|docx?|xlsx?|pptx?)(\?.*)?$", re.I)
MAX_ALT = 125
BROKEN_PREFIX = ("Broken", "Error", "Unreachable")
WORKERS = 8
SAFETY_CAP = 5000  # only stops runaway sites (e.g. endless calendar links); not a normal limit
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; AltTagChecker/1.0)"}
LAZY_ATTRS = ["data-src", "data-lazy-src", "data-original", "data-lazy", "data-srcset", "srcset", "src"]


# ---------- fetching / crawling ----------
def host(u: str) -> str:
    return urlparse(u).netloc.lower().removeprefix("www.")


def normalize(u: str) -> str:
    u, _ = urldefrag(u.strip())
    p = urlparse(u)
    if not p.path:
        u = u + "/" if not p.query else u
    elif p.path != "/" and p.path.endswith("/"):
        u = u.replace(p.path, p.path.rstrip("/"), 1)
    return u


def fetch_page(url: str):
    """Return HTML text, or None if the page can't be fetched or isn't HTML."""
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        if "html" not in r.headers.get("Content-Type", "html").lower():
            return None
        return r.text
    except requests.RequestException:
        return None


def sitemap_urls(start: str) -> list[str]:
    p = urlparse(start)
    root = f"{p.scheme}://{p.netloc}"
    queue = [root + "/sitemap.xml", root + "/sitemap_index.xml"]
    try:
        robots = requests.get(root + "/robots.txt", headers=HEADERS, timeout=10).text
        for line in robots.splitlines():
            if line.lower().startswith("sitemap:"):
                queue.insert(0, line.split(":", 1)[1].strip())
    except requests.RequestException:
        pass
    pages, seen = [], set()
    while queue and len(seen) < 1000:
        sm = queue.pop(0)
        if sm in seen:
            continue
        seen.add(sm)
        try:
            r = requests.get(sm, headers=HEADERS, timeout=15)
            if r.status_code != 200:
                continue
        except requests.RequestException:
            continue
        for loc in re.findall(r"<loc>\s*(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?\s*</loc>", r.text, re.S):
            loc = unescape(loc)
            if re.search(r"\.xml(\.gz)?(\?.*)?$", loc, re.I):
                queue.append(loc)  # nested sitemap
            elif host(loc) == host(start) and not SKIP_EXT.search(loc):
                pages.append(normalize(loc))
    return list(dict.fromkeys(pages))[:SAFETY_CAP]


def crawl(start: str, on_progress) -> dict:
    """Follow internal links breadth-first."""
    pages, seen, frontier = {}, {normalize(start)}, [normalize(start)]
    while frontier and len(pages) < SAFETY_CAP:
        batch = frontier[:16]
        frontier = frontier[len(batch):]
        with ThreadPoolExecutor(WORKERS) as ex:
            results = list(ex.map(fetch_page, batch))
        for url, html in zip(batch, results):
            if not html:
                continue
            pages[url] = html
            on_progress(len(pages), None)
            for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
                link = normalize(urljoin(url, a["href"]))
                if (urlparse(link).scheme in ("http", "https") and host(link) == host(start)
                        and not SKIP_EXT.search(link) and link not in seen):
                    seen.add(link)
                    frontier.append(link)
    return pages


def collect_pages(start: str, on_progress) -> tuple[dict, str]:
    urls = sitemap_urls(start)
    if urls:
        pages = {}
        with ThreadPoolExecutor(WORKERS) as ex:
            futures = {ex.submit(fetch_page, u): u for u in urls}
            for fut in as_completed(futures):
                if (html := fut.result()):
                    pages[futures[fut]] = html
                on_progress(len(pages), len(urls))
        return pages, "sitemap"
    return crawl(start, on_progress), "link crawl"


# ---------- analysis ----------
def real_src(img) -> str:
    """Pick the real image URL, ignoring inline data: placeholders used by lazy loaders."""
    for attr in LAZY_ATTRS:
        val = (img.get(attr) or "").strip()
        if not val:
            continue
        if "srcset" in attr:
            val = val.split(",")[0].strip().split(" ")[0]
        if val and not val.startswith("data:"):
            return val
    return ""


def evaluate(img) -> tuple[str, str]:
    alt = (img.get("alt") or "").strip()
    decorative = img.get("role") in ("presentation", "none") or img.get("aria-hidden") == "true"
    if not alt:  # attribute absent or empty are treated the same
        if decorative:
            return "OK (decorative)", "Marked as decorative"
        return "Missing alt", "No alt text"
    if alt.lower() in GENERIC:
        return "Poor", f'Generic alt text "{alt}"'
    if FILE_LIKE.search(alt):
        return "Poor", "Alt text looks like a file name"
    if alt.lower().startswith(("image of", "picture of", "photo of", "graphic of")):
        return "Warning", 'Redundant prefix ("image of" etc.)'
    if len(alt) > MAX_ALT:
        return "Warning", f"Alt text is {len(alt)} chars (recommended <= {MAX_ALT})"
    return "OK", ""


def link_label(code: int) -> str:
    if code < 400:
        return "OK"
    return f"Broken ({code})" if code in (404, 410) else f"Error ({code})"


def check_image(url: str):
    """Return (image link status, file size in MB, redirected-to URL or None)."""
    try:
        r = requests.head(url, headers=HEADERS, timeout=10, allow_redirects=True)
        code, size = r.status_code, int(r.headers.get("Content-Length") or 0)
        hist, final = r.history, r.url
        if code >= 400 or not size:  # some servers mishandle HEAD: confirm with a real GET
            with requests.get(url, headers=HEADERS, timeout=10, stream=True) as g:
                code, hist, final = g.status_code, g.history, g.url
                if code < 400:
                    size = int(g.headers.get("Content-Length") or 0) or len(g.content)
    except (requests.RequestException, ValueError):
        return "Unreachable", None, None
    label = link_label(code)
    if label == "OK" and hist:
        label = f"Redirected ({hist[0].status_code})"
    size_mb = round(size / (1024 * 1024), 3) if size and code < 400 else None
    return label, size_mb, (final if hist else None)


def analyze(pages: dict, with_size: bool, on_progress=lambda *_: None) -> pd.DataFrame:
    rows = []
    for page_url, html in pages.items():
        for img in BeautifulSoup(html, "html.parser").find_all("img"):
            src = real_src(img)
            if not src:
                continue
            status, issue = evaluate(img)
            full = urljoin(page_url, src)
            rows.append({"Preview": full, "Status": status,
                         "Alt text": (img.get("alt") or "").strip() or None,
                         "Issue": issue, "Image URL": full, "Page": page_url})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    # an image reused across the site is listed once (first page found) with a count of pages using it
    key = ["Image URL", "Alt text"]
    df["Pages used"] = df.groupby(key, dropna=False)["Page"].transform("nunique")
    df = df.drop_duplicates(subset=key, keep="first").reset_index(drop=True)
    df.insert(0, "#", range(1, len(df) + 1))
    if with_size:  # check every unique image once: link status (404 etc.) and file size
        unique = list(dict.fromkeys(df["Image URL"]))
        checked = {}
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futures = {ex.submit(check_image, u): u for u in unique}
            for i, fut in enumerate(as_completed(futures), 1):
                checked[futures[fut]] = fut.result()
                on_progress(i, len(unique))
        df["Image link"] = df["Image URL"].map(lambda u: checked[u][0])
        df["File size (MB)"] = df["Image URL"].map(lambda u: checked[u][1])
        df["Redirected to"] = df["Image URL"].map(lambda u: checked[u][2])
    return df


# ---------- UI ----------
if __name__ == "__main__" or "streamlit" in globals():
    st.title("🖼️ Image Alt Tag Checker")
    st.caption("Scans every page of a website (via sitemap or internal links) and audits each image's alt text and file size.")

    mode = st.radio("Scan", ["Entire website", "Single page"], horizontal=True)
    c1, c2 = st.columns([4, 1])
    url = c1.text_input("Website URL", placeholder="https://example.com")
    with_size = c2.checkbox("Check image links & size", value=True, help="Checks each image URL for 404 / errors and reads its file size in MB (slower).")
    if st.button("Check", type="primary") and url:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        bar = st.progress(0.0, text="Starting...")
        try:
            if mode == "Single page":
                html = fetch_page(url)
                if html is None:
                    raise requests.RequestException("page could not be fetched or is not HTML")
                pages, method = {url: html}, "single page"
            else:
                bar.progress(0.0, text="Looking for sitemap / crawling pages...")
                pages, method = collect_pages(url, lambda d, t: bar.progress(
                    min(d / t, 1.0) if t else d / (d + 50), text=f"Fetched {d} pages" + (f" of {t}" if t else "") + "..."))
            if not pages:
                raise requests.RequestException("no pages could be fetched")
            df = analyze(pages, with_size,
                         lambda d, t: bar.progress(d / t, text=f"Checking image links ({d}/{t})..."))
            st.session_state.update(df=df, url=url, n_pages=len(pages), method=method)
        except requests.RequestException as e:
            st.session_state.pop("df", None)
            st.error(f"Could not scan: {e}")
        bar.empty()

    df = st.session_state.get("df")  # kept in session so filters don't wipe results
    if df is not None:
        st.write(f"Results for **{st.session_state['url']}**: {st.session_state['n_pages']} page(s) scanned "
                 f"via {st.session_state['method']}")
        if df.empty:
            st.info("No images found. (Images injected by JavaScript won't appear in fetched HTML.)")
        else:
            total = len(df)
            ok = int(df.Status.str.startswith("OK").sum())
            m = st.columns(7)
            m[0].metric("Pages", st.session_state["n_pages"])
            m[1].metric("Unique images", total)
            m[2].metric("Missing alt", int((df.Status == "Missing alt").sum()))
            m[3].metric("Poor / Warning", int(df.Status.isin(["Poor", "Warning"]).sum()))
            m[4].metric("OK", ok)
            has_links = "Image link" in df.columns
            is_broken = df["Image link"].str.startswith(BROKEN_PREFIX) if has_links else None
            is_redirect = df["Image link"].str.startswith("Redirected") if has_links else None
            m[5].metric("Broken image links", int(is_broken.sum()) if has_links else "-")
            m[6].metric("Redirected images", int(is_redirect.sum()) if has_links else "-")
            st.progress(ok / total, text=f"{ok / total:.0%} of images pass")

            options = sorted(df.Status.unique())
            st.write("**Filter by status**")
            cols = st.columns(len(options))
            chosen = [s for col, s in zip(cols, options)
                      if col.checkbox(f"{s} ({int((df.Status == s).sum())})", value=True, key=f"flt_{s}")]
            f1, f2, f3, f4 = st.columns([3, 3, 2, 2])
            page_pick = f1.selectbox("Page", ["All pages"] + sorted(df["Page"].unique()))
            query = f2.text_input("Search alt text / URL")
            only_broken = f3.checkbox("Only broken image links", disabled=not has_links)
            only_redirect = f4.checkbox("Only redirected images", disabled=not has_links)

            view = df[df.Status.isin(chosen)]
            if page_pick != "All pages":
                view = view[view["Page"] == page_pick]
            if only_broken:
                view = view[is_broken.loc[view.index]]
            if only_redirect:
                view = view[is_redirect.loc[view.index]]
            if query:
                q = query.lower()
                view = view[view["Alt text"].fillna("").str.lower().str.contains(q, regex=False)
                            | view["Image URL"].str.lower().str.contains(q, regex=False)]
            st.caption(f"Showing {len(view)} of {total} unique images")

            st.dataframe(
                view, use_container_width=True, hide_index=True, row_height=60,
                column_config={
                    "Preview": st.column_config.ImageColumn("Preview", width="small"),
                    "Image URL": st.column_config.LinkColumn("Image URL"),
                    "Page": st.column_config.LinkColumn("First found on"),
                    "Pages used": st.column_config.NumberColumn("Pages used", format="%d"),
                    "Image link": st.column_config.TextColumn("Image link"),
                    "Redirected to": st.column_config.LinkColumn("Redirected to"),
                    "Alt text": st.column_config.TextColumn("Alt text", width="large"),
                    "File size (MB)": st.column_config.NumberColumn("File size (MB)", format="%.3f"),
                },
            )
            st.download_button("Download CSV", df.drop(columns=["Preview"]).to_csv(index=False).encode(),
                               "alt_tag_report.csv", "text/csv")
