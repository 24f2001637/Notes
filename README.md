# Course Notes

Personal study notes published via GitHub Pages:
https://24f2001637.github.io/Notes/

## Adding New Notes

1. Add any `.html` (or `.pdf`) note file to the repository root or into a subject subfolder (for example, `linear_algebra.html` or `physics/mechanics.html`).
2. *(Optional)* Run `python scripts/generate_index.py` if you want to refresh the local `index.html` preview before pushing.
3. Commit and push to `main`:
   ```bash
   git add .
   git commit -m "Add new notes"
   git push
   ```
   GitHub Actions automatically scans all notes, updates `index.html`, and deploys the site to GitHub Pages.
