import json
import os
import secrets
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from dotenv import dotenv_values, load_dotenv
from flask import Flask, abort, jsonify, render_template, request, send_file
from PIL import Image
from pypdf import PdfReader
from werkzeug.exceptions import HTTPException

from pipeline import PipelineError, SarvamPipeline, friendly_error, page_selection, write_json, write_text
from rendering import render_notes


ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
LANGUAGES = {'en-IN': 'English', 'hi-IN': 'Hindi', 'ta-IN': 'Tamil', 'te-IN': 'Telugu',
             'kn-IN': 'Kannada', 'ml-IN': 'Malayalam', 'mr-IN': 'Marathi', 'bn-IN': 'Bengali',
             'gu-IN': 'Gujarati', 'pa-IN': 'Punjabi', 'od-IN': 'Odia', 'ur-IN': 'Urdu'}
AUDIO_TYPES = {'.mp3', '.wav', '.m4a', '.aac', '.ogg', '.flac', '.webm', '.mp4', '.amr'}
DOCUMENT_TYPES = {'.pdf', '.png', '.jpg', '.jpeg'}


def api_key():
    return os.getenv('SARVAM_API_KEY', '').strip() or (dotenv_values(ROOT / '.env').get('SARVAM_API_KEY') or '').strip()


def create_app(data_dir=None, pipeline_factory=SarvamPipeline):
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=600 * 1024 * 1024, MAX_FORM_MEMORY_SIZE=512 * 1024,
                      TRUSTED_HOSTS=['127.0.0.1', 'localhost', '[::1]'])
    data = Path(data_dir or ROOT / '.data')
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_urlsafe(32)
    executor = ThreadPoolExecutor(max_workers=1)
    lock = threading.RLock()
    active = set()
    app.extensions['executor'] = executor
    app.extensions['csrf_token'] = token

    def folder_for(job_id):
        if len(job_id) != 32 or any(c not in '0123456789abcdef' for c in job_id):
            abort(404)
        folder = data / job_id
        if not (folder / 'job.json').is_file():
            abort(404)
        return folder

    def read_job(folder):
        return json.loads((folder / 'job.json').read_text())

    def read_courses():
        path = data / 'courses.json'
        return json.loads(path.read_text()) if path.exists() else []

    def validate_course(course_id):
        if not isinstance(course_id, str) or (course_id and not any(course['id'] == course_id for course in read_courses())):
            abort(400, description='Choose an existing course.')
        return course_id

    def update(folder, **changes):
        with lock:
            job = read_job(folder)
            job.update(changes)
            write_json(folder / 'job.json', job)
        return job

    # A restart must never leave the UI polling a job that has no worker.
    for path in data.glob('*/job.json'):
        job = json.loads(path.read_text())
        if job['status'] not in ('completed', 'failed'):
            update(path.parent, status='failed', error='The app restarted during processing. Retry to resume saved work.')

    def work(folder):
        pipeline = None
        try:
            pipeline = pipeline_factory(api_key(), folder,
                lambda stage, message, progress: update(folder, status='processing', stage=stage, message=message, progress=progress))
            pipeline.run(read_job(folder))
            update(folder, status='completed', stage='completed', message='Your class notes are ready', progress=100, error=None)
        except Exception as exc:
            # Do not log exception bodies: signed URLs or user material may be included.
            app.logger.warning('Class processing failed (%s)', type(exc).__name__)
            update(folder, status='failed', error=friendly_error(exc))
        finally:
            if pipeline:
                pipeline.close()
            with lock:
                active.discard(folder.name)

    def queue(folder):
        with lock:
            if active:
                abort(409, description='A class is already processing. Wait for it to finish before starting another.')
            active.add(folder.name)
            update(folder, status='queued', stage='queued', message='Preparing your class', error=None)
            executor.submit(work, folder)

    @app.before_request
    def protect_local_app():
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and not secrets.compare_digest(request.headers.get('X-CSRF-Token', ''), token):
            abort(403, description='Refresh the page before making changes.')

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.errorhandler(HTTPException)
    def handle_http(exc):
        if request.path.startswith('/api/'):
            message = 'The upload is too large. Keep the total under 600 MB.' if exc.code == 413 else exc.description
            return jsonify(error=message), exc.code
        return exc

    @app.get('/')
    def index():
        return render_template('index.html', csrf_token=token, languages=LANGUAGES)

    @app.get('/api/config')
    def config():
        load_dotenv(ROOT / '.env', override=False)
        return jsonify(configured=bool(api_key()))

    @app.get('/api/classes')
    def classes():
        jobs = [read_job(path.parent) for path in data.glob('*/job.json')]
        return jsonify(sorted(jobs, key=lambda job: job['created_at'], reverse=True))

    @app.get('/api/courses')
    def courses():
        return jsonify(read_courses())

    @app.post('/api/courses')
    def create_course():
        body = request.get_json(silent=True)
        name = body.get('name') if isinstance(body, dict) else None
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
            abort(400, description='Enter a course name of 1–100 characters.')
        with lock:
            courses = read_courses()
            if any(course['name'].casefold() == name.strip().casefold() for course in courses):
                abort(409, description='A course with this name already exists.')
            course = {'id': uuid.uuid4().hex, 'name': name.strip(), 'color': len(courses) % 5}
            courses.append(course)
            write_json(data / 'courses.json', courses)
        return jsonify(course), 201

    @app.patch('/api/classes/<job_id>/course')
    def move_class(job_id):
        folder = folder_for(job_id)
        body = request.get_json(silent=True)
        course_id = validate_course(body.get('course_id') if isinstance(body, dict) else None)
        return jsonify(update(folder, course_id=course_id))

    @app.post('/api/classes')
    def create_class():
        load_dotenv(ROOT / '.env', override=False)
        if not api_key():
            abort(400, description='Add SARVAM_API_KEY to the .env file in note_taker, then refresh this page.')
        with lock:
            if active:
                abort(409, description='A class is already processing.')
        title = request.form.get('title', '').strip() or 'Untitled class'
        course_id = validate_course(request.form.get('course_id', ''))
        if len(title) > 160:
            abort(400, description='Keep the class title under 160 characters.')
        notes_language = request.form.get('notes_language', 'English').strip()
        language = request.form.get('document_language', 'en-IN')
        if language not in LANGUAGES or notes_language not in LANGUAGES.values():
            abort(400, description='Choose a supported language.')
        audio = request.files.getlist('recording')
        if len(audio) != 1 or not audio[0].filename:
            abort(400, description='Upload one class recording.')
        docs = [(kind, upload) for kind in ('textbook', 'slides', 'board') for upload in request.files.getlist(kind) if upload.filename]
        if len(docs) > 40:
            abort(400, description='Upload at most 40 supporting files for one class.')
        folder = data / uuid.uuid4().hex
        folder.mkdir(mode=0o700)
        try:
            def save(upload, kind, index):
                name = Path(upload.filename.replace('\\', '/')).name[:200]
                suffix = Path(name).suffix.lower()
                if suffix not in (AUDIO_TYPES if kind == 'recording' else DOCUMENT_TYPES):
                    raise PipelineError(f'{name}: unsupported format. Use audio files, PDF slides/textbooks, or PNG/JPEG images.')
                path = folder / f'upload-{index}{suffix}'
                upload.save(path)
                size = path.stat().st_size
                if not size:
                    raise PipelineError(f'{name} is empty.')
                if size > (400 if kind == 'recording' else 190) * 1024 * 1024:
                    raise PipelineError(f'{name} is too large. Audio limit: 400 MB; each supporting file: 190 MB.')
                result = {'name': name, 'kind': kind, 'path': path.name, 'size': size}
                if suffix == '.pdf':
                    reader = PdfReader(path)
                    if reader.is_encrypted:
                        raise PipelineError(f'{name}: upload an unlocked PDF.')
                    if not len(reader.pages):
                        raise PipelineError(f'{name} has no pages.')
                    selection = request.form.get('textbook_pages', '') if kind == 'textbook' else ''
                    result['pages'] = selection
                    result['page_count'] = len(page_selection(selection, len(reader.pages)))
                elif kind != 'recording':
                    with Image.open(path) as image:
                        image.verify()
                return result
            saved_audio = save(audio[0], 'recording', 0)
            saved_docs = [save(upload, kind, index + 1) for index, (kind, upload) in enumerate(docs)]
            job = {'id': folder.name, 'title': title, 'course_id': course_id, 'created_at': datetime.now(timezone.utc).isoformat(),
                   'status': 'queued', 'stage': 'queued', 'message': 'Preparing your class', 'progress': 0,
                   'audio': saved_audio, 'documents': saved_docs, 'notes_language': notes_language,
                   'document_language': language, 'error': None}
            write_json(folder / 'job.json', job)
            queue(folder)
        except Exception as exc:
            shutil.rmtree(folder)
            if isinstance(exc, HTTPException):
                raise
            abort(400, description=str(exc) if isinstance(exc, PipelineError) else 'A supporting file could not be read. Check that it is a valid, unlocked PDF or PNG/JPEG image.')
        return jsonify(job), 202

    @app.get('/api/classes/<job_id>')
    def get_class(job_id):
        folder = folder_for(job_id)
        job = read_job(folder)
        notes = folder / 'notes.md'
        if notes.exists() and job['status'] == 'completed':
            job['notes'] = notes.read_text()
            job['html'] = render_notes(job['notes'])
        job['has_transcript'] = (folder / 'transcript.md').exists()
        job['has_sources'] = (folder / 'sources.json').exists()
        job['has_draft'] = (folder / 'draft.md').exists()
        return jsonify(job)

    @app.post('/api/classes/<job_id>/retry')
    def retry(job_id):
        folder = folder_for(job_id)
        if read_job(folder)['status'] != 'failed':
            abort(409, description='Only failed jobs can be retried.')
        if not api_key():
            abort(400, description='Configure SARVAM_API_KEY first.')
        queue(folder)
        return jsonify(ok=True), 202

    @app.put('/api/classes/<job_id>/notes')
    def save_notes(job_id):
        folder = folder_for(job_id)
        if read_job(folder)['status'] != 'completed':
            abort(409, description='Wait until the notes are ready.')
        notes = (request.get_json(silent=True) or {}).get('notes')
        if not isinstance(notes, str) or not notes.strip() or len(notes.encode('utf-8')) > 500_000:
            abort(400, description='Notes must contain text and be smaller than 500 KB.')
        with lock:
            write_text(folder / 'notes.md', notes)
        return jsonify(html=render_notes(notes))

    @app.get('/api/classes/<job_id>/download/<artifact>')
    def download(job_id, artifact):
        if artifact not in {'notes.md', 'transcript.md', 'sources.json', 'draft.md'}:
            abort(404)
        folder = folder_for(job_id)
        if not (folder / artifact).is_file():
            abort(404)
        return send_file(folder / artifact, as_attachment=True, download_name=artifact)

    return app


if __name__ == '__main__':
    create_app().run(host='127.0.0.1', port=8000, debug=False, threaded=True)
