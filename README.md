# Classnote · Lecture Notes from Audio and Documents

Classnote combines lecture audio, PDFs and handwritten material into study notes. The Flask app runs locally and uses Sarvam services for transcription, document processing and generation.

## Local setup

Create a virtual environment and install dependencies from the repository root.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

If you do not already have a `.env` file, copy [the template](.env.example) to `.env` and set `SARVAM_API_KEY`. Run `python app.py` and open [Classnote](http://127.0.0.1:8000).

Use material you have permission to send to the provider. Keep keys and recordings out of version control. Check generated equations and source references against the original lecture.

## How it works

| Component | Responsibility |
| --- | --- |
| [Web app](app.py) | Classes, uploads, jobs and downloads |
| [Processing pipeline](pipeline.py) | Transcription, page selection and note generation |
| [Rendering](rendering.py) | Markdown and equation presentation |
| [Client](static/app.js) | Browser interactions and API errors |

## Tests

Install Node.js for the client tests. The Python development requirements include the application dependencies.

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests/test_app.py
node --test tests/test_api.cjs
```
