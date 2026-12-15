import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

st.set_page_config(page_title="Image Alt Tag Checker", page_icon="🖼️", layout="wide")

GENERIC = {"image", "img", "photo", "picture", "pic", "graphic", "banner", "logo", "icon", "untitled"}
FILE_LIKE = re.compile(r"\.(jpe?g|png|gif|webp|svg|avif|bmp)$|^(img|dsc|image)[-_ ]?\d+", re.I)
MAX_ALT = 125
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; AltTagChecker/1.0)"}
LAZY_ATTRS = ["data-src", "data-lazy-src", "data-original", "data-lazy", "data-srcset", "srcset", "src"]


def fetch_html(url: str) -> str:
    r = requests.get(url, headers=HEADERS, timeout=15)
    r.raise_for_status()
    return r.text


def real_src(img) -> str:
    """Pick the real image URL, ignoring inline data: placeholders used by lazy loaders."""
    for attr in LAZY_ATTRS:
        val = (img.get(attr) or "").strip()
        if not val:
            continue
        if "srcset" in attr:  # take first candidate: "url 1x, url2 2x"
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


def measure(url: str) -> dict:
    """Return the image file size in MB (uses Content-Length when available)."""
    out = {"File size (MB)": None}
    if not url:
        return out
    try:
        with requests.get(url, headers=HEADERS, timeout=10, stream=True) as r:
            r.raise_for_status()
            size = int(r.headers.get("Content-Length", 0))
            if not size:  # header missing: download to count bytes
                size = len(r.content)
        out["File size (MB)"] = round(size / (1024 * 1024), 3)
    except Exception:
        pass
    return out


def analyze(html: str, base_url: str, with_size: bool) -> pd.DataFrame:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for img in soup.find_all("img"):
        src = real_src(img)
        if not src:  # only an inline placeholder or nothing: ignore
            continue
        status, issue = evaluate(img)
        rows.append({
            "Preview": urljoin(base_url, src),
            "Status": status,
            "Alt text": (img.get("alt") or "").strip() or None,
            "Issue": issue,
            "Image URL": urljoin(base_url, src),
        })
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df.insert(0, "#", range(1, len(df) + 1))
    if with_size:
        with ThreadPoolExecutor(max_workers=8) as ex:
            sizes = list(ex.map(measure, df["Image URL"]))
        df = pd.concat([df, pd.DataFrame(sizes)], axis=1)
    return df


st.title("🖼️ Image Alt Tag Checker")
st.caption("Enter a website URL to audit every image's alt text and file size.")

col_a, col_b = st.columns([4, 1])
url = col_a.text_input("Website URL", placeholder="https://example.com")
with_size = col_b.checkbox("Measure file size", value=True,
                           help="Reads each image's file size in MB (slower).")

if st.button("Check page", type="primary") and url:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        with st.spinner("Fetching page and analyzing images..."):
            html = fetch_html(url)
            st.session_state["df"] = analyze(html, url, with_size)
            st.session_state["url"] = url
    except requests.RequestException as e:
        st.session_state.pop("df", None)
        st.error(f"Could not fetch the page: {e}")

df = st.session_state.get("df")  # kept in session so filters don't wipe results
if df is not None:
    st.write(f"Results for **{st.session_state['url']}**")
    if df.empty:
        st.info("No images found. (Images injected by JavaScript won't appear in fetched HTML.)")
    else:
        total = len(df)
        ok = int(df.Status.str.startswith("OK").sum())
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Images", total)
        c2.metric("Missing alt", int((df.Status == "Missing alt").sum()))
        c3.metric("Poor / Warning", int(df.Status.isin(["Poor", "Warning"]).sum()))
        c4.metric("OK", ok)
        st.progress(ok / total, text=f"{ok / total:.0%} of images pass")

        options = sorted(df.Status.unique())
        st.write("**Filter by status**")
        cols = st.columns(len(options) + 1)
        chosen = []
        for col, status in zip(cols, options):
            count = int((df.Status == status).sum())
            if col.checkbox(f"{status} ({count})", value=True, key=f"flt_{status}"):
                chosen.append(status)
        query = cols[-1].text_input("Search alt text / URL")

        view = df[df.Status.isin(chosen)]
        if query:
            q = query.lower()
            view = view[view["Alt text"].fillna("").str.lower().str.contains(q, regex=False)
                        | view["Image URL"].str.lower().str.contains(q, regex=False)]
        st.caption(f"Showing {len(view)} of {total} images")

        st.dataframe(
            view, use_container_width=True, hide_index=True, row_height=60,
            column_config={
                "Preview": st.column_config.ImageColumn("Preview", width="small"),
                "Image URL": st.column_config.LinkColumn("Image URL"),
                "Alt text": st.column_config.TextColumn("Alt text", width="large"),
                "File size (MB)": st.column_config.NumberColumn("File size (MB)", format="%.3f"),
            },
        )
        st.download_button("Download CSV", df.drop(columns=["Preview"]).to_csv(index=False).encode(),
                           "alt_tag_report.csv", "text/csv")
