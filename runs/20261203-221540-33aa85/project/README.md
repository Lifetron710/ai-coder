# Daily Digest

A runnable Python application that fetches BBC News and The Guardian RSS feeds for Science and Technology, filters articles to the last 24 hours in UTC, deduplicates and groups stories, ranks them deterministically, and presents Brief or Standard summaries through a Streamlit page, an offline example, and a pytest suite.

## Setup

1. Create and activate a virtual environment (optional but recommended):

   ```bash
   python -m venv .venv
   source .venv/bin/activate   # Linux/macOS
   .venv\Scripts\activate      # Windows
   ```

2. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

## Launch the Streamlit app

From the project root, run:

```bash
python -m streamlit run app.py
```

The app opens in your browser. Use the sidebar to choose categories, story limit, detail level, and mode (Fixture or Live). Fixture mode uses bundled RSS and metadata files and does not access the network. Live mode fetches the configured feeds over HTTP.

## Run the offline example

```bash
python example.py
```

This prints a fixture digest using bundled files and exits successfully without network access.

## Run the tests

```bash
python -m pytest tests
```
