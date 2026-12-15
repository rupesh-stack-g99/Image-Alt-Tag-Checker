# 🖼️ Image Alt Tag Checker

A Streamlit app that audits a web page (or pasted HTML) for image alt-text problems.

## Checks
- Missing `alt` attribute
- Empty alt (allowed only for decorative images)
- Generic text ("image", "photo") or file-name-like alt text
- Redundant prefixes ("image of ...")
- Alt text longer than 125 characters

Includes lazy-load support (`data-src`), summary metrics, status filter, and CSV export.

## Run locally
```bash
pip install -r requirements.txt
streamlit run app.py
```

## Push to GitHub
```bash
git init
git add .
git commit -m "Add image alt tag checker"
git branch -M main
git remote add origin https://github.com/<your-username>/alt-tag-checker.git
git push -u origin main
```

## Deploy free on Streamlit Community Cloud
1. Go to https://share.streamlit.io and sign in with GitHub.
2. Click **New app**, pick this repo, branch `main`, main file `app.py`.
3. Click **Deploy**.

## Limitations
Only static HTML is analyzed; images added by JavaScript after page load aren't detected.
