import re
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from urllib.parse import urljoin

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup
from PIL import Image

st.set_page_config(page_title="Image Alt Tag Checker", page_icon="🖼️", layout="wide")

GENERIC = {"image", "img", "photo", "picture", "pic", "graphic", "banner", "logo", "icon", "untitled"}
FILE_LIKE = re.compile(r"\.(jpe?g|png|gif|webp|svg|avif|bmp)$|^(img|dsc|image)[-_ ]?\d+", re.I)
MAX_ALT = 125
MAX_DOWNLOAD = 8 * 1024 * 1024  # skip size measuring for files above 8 MB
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
    if not img.has_attr("alt"):
        return "Missing", "No alt attribute"
    alt = (img.get("alt") or "").strip()
    decorative = img.get("role") in ("presentation", "none") or img.get("aria-hidden") == "true"
    if not alt:
        return ("OK (decorative)", "Empty alt on decorative image") if decorative else (
            "Empty", "Empty alt - fine only if the image is purely decorative")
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
    """Download an image and return pixel dimensions and file size."""
    out = {"Width (px)": None, "Height (px)": None, "File size (KB)": None}
    if not url:
        return out
    try:
        with requests.get(url, headers=HEADERS, timeout=10, stream=True) as r:
            r.raise_for_status()
            declared = int(r.headers.get("Content-Length", 0))
            if declared > MAX_DOWNLOAD:
                out["File size (KB)"] = round(declared / 1024, 1)
                return out
            data = r.content
        out["File size (KB)"] = round(len(data) / 1024, 1)
        try:
            with Image.open(BytesIO(data)) as im:
                out["Width (px)"], out["Height (px)"] = im.size
        except Exception:
            pass  # e.g. SVG - size in KB still reported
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
            "Alt text": img.get("alt") if img.has_attr("alt") else None,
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
st.caption("Enter a website URL to audit every image's alt text and size.")

col_a, col_b = st.columns([4, 1])
url = col_a.text_input("Website URL", placeholder="https://example.com")
with_size = col_b.checkbox("Measure image size", value=True,
                           help="Downloads each image to read its pixel dimensions and file size (slower).")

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
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Images", total)
        c2.metric("Missing alt", int((df.Status == "Missing").sum()))
        c3.metric("Empty alt", int((df.Status == "Empty").sum()))
        c4.metric("Poor / Warning", int(df.Status.isin(["Poor", "Warning"]).sum()))
        c5.metric("OK", ok)
        st.progress(ok / total, text=f"{ok / total:.0%} of images pass")

        f1, f2 = st.columns([2, 1])
        options = sorted(df.Status.unique())
        chosen = f1.multiselect("Filter by status", options, default=options)
        query = f2.text_input("Search alt text / URL")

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
            },
        )
        st.download_button("Download CSV", df.drop(columns=["Preview"]).to_csv(index=False).encode(),
                           "alt_tag_report.csv", "text/csv")
