import re
from urllib.parse import urljoin

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

st.set_page_config(page_title="Image Alt Tag Checker", page_icon="🖼️", layout="wide")

GENERIC = {"image", "img", "photo", "picture", "pic", "graphic", "banner", "logo", "icon", "untitled"}
FILE_LIKE = re.compile(r"\.(jpe?g|png|gif|webp|svg|avif|bmp)$|^(img|dsc|image)[-_ ]?\d+", re.I)
MAX_LEN = 125
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; AltTagChecker/1.0)"}


def fetch_html(url: str) -> str:
    r = requests.get(url, headers=HEADERS, timeout=15)
    r.raise_for_status()
    return r.text


def evaluate(img) -> tuple[str, str]:
    """Return (status, issue) for an <img> tag."""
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
        return "Warning", 'Redundant prefix ("image of" etc.) - screen readers already announce images'
    if len(alt) > MAX_LEN:
        return "Warning", f"Alt text is {len(alt)} chars (recommended <= {MAX_LEN})"
    return "OK", ""


def analyze(html: str, base_url: str = "") -> pd.DataFrame:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for i, img in enumerate(soup.find_all("img"), 1):
        src = img.get("src") or img.get("data-src") or img.get("data-lazy-src") or ""
        status, issue = evaluate(img)
        rows.append({
            "#": i,
            "Status": status,
            "Issue": issue,
            "Alt text": img.get("alt"),
            "Image URL": urljoin(base_url, src) if base_url and src else src,
        })
    return pd.DataFrame(rows)


st.title("🖼️ Image Alt Tag Checker")
st.caption("Audit a web page for missing, empty, or low-quality image alt text.")

mode = st.radio("Input", ["Page URL", "Paste HTML"], horizontal=True)
html, base = None, ""

if mode == "Page URL":
    url = st.text_input("URL", placeholder="https://example.com")
    if st.button("Check page", type="primary") and url:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        try:
            with st.spinner("Fetching page..."):
                html, base = fetch_html(url), url
        except requests.RequestException as e:
            st.error(f"Could not fetch the page: {e}")
else:
    pasted = st.text_area("HTML", height=250)
    if st.button("Check HTML", type="primary") and pasted.strip():
        html = pasted

if html:
    df = analyze(html, base)
    if df.empty:
        st.info("No <img> tags found. (Images injected by JavaScript won't appear in fetched HTML.)")
    else:
        total = len(df)
        missing = (df.Status == "Missing").sum()
        empty = (df.Status == "Empty").sum()
        issues = df.Status.isin(["Poor", "Warning"]).sum()
        ok = df.Status.str.startswith("OK").sum()

        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Images", total)
        c2.metric("Missing alt", int(missing))
        c3.metric("Empty alt", int(empty))
        c4.metric("Poor / Warning", int(issues))
        c5.metric("OK", int(ok))
        st.progress(ok / total, text=f"{ok / total:.0%} of images pass")

        options = sorted(df.Status.unique())
        chosen = st.multiselect("Filter by status", options, default=[s for s in options if not s.startswith("OK")] or options)
        view = df[df.Status.isin(chosen)]
        st.dataframe(
            view, use_container_width=True, hide_index=True,
            column_config={"Image URL": st.column_config.LinkColumn("Image URL")},
        )
        st.download_button("Download CSV", df.to_csv(index=False).encode(), "alt_tag_report.csv", "text/csv")
