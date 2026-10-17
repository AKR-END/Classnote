import io
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
from PIL import Image
from pypdf import PdfReader, PdfWriter
import pytest
from sarvamai import SarvamAI

from app import create_app
from rendering import render_notes
from pipeline import (PipelineError, SarvamPipeline, document_parts,
                      page_selection, transcript_text, write_json, write_text)


def pdf_bytes(pages=1):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def image_bytes():
    output = io.BytesIO()
    Image.new('RGB', (20, 20), 'white').save(output, format='PNG')
    return output.getvalue()


def wait_done(client, job_id):
    for _ in range(100):
        result = client.get(f'/api/classes/{job_id}').json
        if result['status'] in ('completed', 'failed'):
            return result
        time.sleep(.02)
    pytest.fail('Worker did not finish')


def test_pdf_splits_preserve_selected_pages_and_order(tmp_path):
    path = tmp_path / 'book.pdf'
    path.write_bytes(pdf_bytes(25))
    parts = document_parts(path, '3-14, 20', tmp_path / 'parts')
    assert [len(PdfReader(file).pages) for file, _ in parts] == [10, 3]
    assert [page for _, pages in parts for page in pages] == list(range(3, 15)) + [20]
    assert page_selection('2, 1-3', 5) == [0, 1, 2]


@pytest.mark.parametrize('selection', ['0', '4-2', '26', '1-999999999', 'all', '1,'])
def test_invalid_pages_fail_without_silent_omission(selection):
    with pytest.raises(PipelineError):
        page_selection(selection, 25)


def test_transcript_preserves_timestamps_and_speakers():
    data = {'diarized_transcript': {'entries': [{'start_time_seconds': 3662.4,
             'speaker_id': '1', 'transcript': 'Study this proof yourself.'}]}}
    assert transcript_text(data) == '[01:01:02] Speaker 1: Study this proof yourself.'
    assert transcript_text({'timestamps': {'chunks': ['hello'], 'start_time_seconds': [12]}}) == '[00:00:12] hello'


def test_renderer_blocks_scripts_and_preserves_math():
    html = render_notes('# Lesson\n\n<script>alert(1)</script> [bad](javascript:alert(1))\n\n$$x_1 = \\frac{a}{b}$$')
    assert '<script' not in html and 'href="javascript:' not in html
    assert '$$x_1 = \\frac{a}{b}$$' in html


@pytest.fixture
def provider(tmp_path):
    pipeline = SarvamPipeline('test-key-not-real', tmp_path, Mock())
    yield pipeline
    pipeline.close()


def test_document_wire_format_and_resume(provider, tmp_path):
    file = tmp_path / 'board.png'
    file.write_bytes(image_bytes())
    calls = []
    def respond(request):
        calls.append(request)
        if request.url.path.endswith('/digitise'):
            body = request.read()
            assert b'name="language"' in body and b'en-IN' in body
            assert b'name="file"' in body
            assert request.headers['api-subscription-key'] == 'test-key-not-real'
            return httpx.Response(201, json={'job_id': 'document-1', 'status':'pending', 'run_id':'run-1'})
        if request.url.path.endswith('/status'):
            return httpx.Response(200, json={'job_id':'document-1', 'status': 'completed', 'pipeline':'digitise',
                'usage':{'pages_total':1, 'pages_processed':1, 'pages_succeeded':1, 'pages_failed':0},
                'created_at':'2026-10-17T00:00:00Z', 'updated_at':'2026-10-17T00:00:00Z'})
        assert request.url.path.endswith('/results') and request.url.params['format'] == 'md'
        return httpx.Response(200, json={'job_id':'document-1', 'type':'digitise', 'status':'completed',
            'usage':{'pages_total':1}, 'documents':[{'file_name':'board.png', 'pages':[{'page_number':1, 'content':'# Board\nA = B'}]}]})
    provider.sdk_http.close()
    provider.sdk_http = httpx.Client(transport=httpx.MockTransport(respond))
    provider.client = SarvamAI(api_subscription_key='test-key-not-real', httpx_client=provider.sdk_http)
    assert '# Board\nA = B' in provider.digitise(file, 'doc-0-0', 'en-IN', True)
    assert '# Board\nA = B' in provider.digitise(file, 'doc-0-0', 'en-IN', True)
    assert len(calls) == 3


def test_partial_document_fails_instead_of_generating_incomplete_notes(provider, tmp_path):
    file = tmp_path / 'board.png'; file.write_bytes(image_bytes())
    provider.state = {'documents': {'doc-0-0': 'existing-job'}}
    provider.client = Mock()
    provider.client.doc_ai.get_status.return_value = SimpleNamespace(status='partially_completed')
    with pytest.raises(PipelineError, match='every page'):
        provider.digitise(file, 'doc-0-0', 'en-IN')
    assert not (tmp_path / 'doc-0-0.md').exists()


def test_missing_document_page_is_not_silently_omitted(provider, tmp_path):
    file = tmp_path / 'slides.pdf'; file.write_bytes(pdf_bytes(2))
    provider.state = {'documents': {'doc-0-0': 'existing-job'}}
    provider.client = Mock()
    provider.client.doc_ai.get_status.return_value = SimpleNamespace(status='completed')
    provider.client.doc_ai.get_results.return_value = SimpleNamespace(status='completed',
        usage=SimpleNamespace(pages_failed=0), documents=[SimpleNamespace(pages=[SimpleNamespace(page_number=1, content='First page only')])])
    with pytest.raises(PipelineError, match='every page'):
        provider.digitise(file, 'doc-0-0', 'en-IN')
    assert not (tmp_path / 'doc-0-0.md').exists()


def test_signed_download_does_not_receive_api_key(provider):
    def respond(request):
        assert 'api-subscription-key' not in request.headers
        assert 'authorization' not in request.headers
        return httpx.Response(200, content=b'result')
    provider.http.close()
    provider.http = httpx.Client(transport=httpx.MockTransport(respond))
    assert provider.download('https://files.example/output') == b'result'


def test_new_key_can_be_read_from_env_file_after_startup(tmp_path, monkeypatch):
    from app import api_key
    monkeypatch.setattr('app.ROOT', tmp_path)
    monkeypatch.setenv('SARVAM_API_KEY', '')
    write_text(tmp_path / '.env', 'SARVAM_API_KEY=test-key-not-real\n')
    assert api_key() == 'test-key-not-real'


def test_generation_continues_truncated_output_and_caches(provider, tmp_path):
    provider.client = Mock()
    provider.client.chat.completions.side_effect = [
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='First '), finish_reason='length')]),
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='second.'), finish_reason='stop')])]
    assert provider.complete('Create notes', 'notes.md') == 'First second.'
    assert provider.complete('Create notes', 'notes.md') == 'First second.'
    assert provider.client.chat.completions.call_count == 2
    kwargs = provider.client.chat.completions.call_args.kwargs
    assert kwargs['model'] == 'sarvam-105b' and kwargs['reasoning_effort'] is None


def test_oversized_context_rejected_without_truncation(provider):
    provider.client = Mock()
    with pytest.raises(PipelineError, match='No input has been truncated'):
        provider.complete('x' * 360001, 'notes.md')
    provider.client.chat.completions.assert_not_called()


def test_speech_resumes_existing_pending_job_without_reupload(provider, tmp_path):
    provider.state = {'speech': {'id': 'already-started', 'started': False}}
    speech = Mock()
    speech.get_status.side_effect = [SimpleNamespace(job_state='Pending'), SimpleNamespace(job_state='Completed')]
    speech.get_file_results.return_value = {'failed': [], 'successful':[{'output_file':'0.json'}]}
    provider.client = Mock()
    provider.client.speech_to_text_job.get_job.return_value = speech
    provider.client.speech_to_text_job.get_download_links.return_value = SimpleNamespace(download_urls={'0.json':SimpleNamespace(file_url='https://files.example/transcript')})
    provider.download = Mock(return_value=json.dumps({'transcript':'A complete lecture'}).encode())
    assert provider.transcribe(tmp_path / 'recording.wav') == 'A complete lecture'
    speech.upload_files.assert_not_called()
    speech.start.assert_not_called()


def test_full_upload_pipeline_editor_and_download(tmp_path, monkeypatch):
    monkeypatch.setenv('SARVAM_API_KEY', 'test-key-not-real')
    instances = []
    class LocalProvider(SarvamPipeline):
        def __init__(self, key, folder, progress):
            super().__init__(key, folder, progress)
            self.client = Mock()
            self.client.chat.completions.side_effect = [
                SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='# Draft\nExplanation'), finish_reason='stop')]),
                SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='# Complete notes\n\n**Self-study explained**\n\n$$x_1=2$$'), finish_reason='stop')])]
            instances.append(self)
        def transcribe(self, audio):
            assert audio.exists()
            text = '[00:00:01] Speaker 0: Prove this yourself. Jordan form is next class.'
            write_text(self.folder / 'transcript.md', text)
            return text
        def digitise(self, source, cache_id, language, handwritten=False):
            assert source.exists()
            return 'The eigenvector definition and a worked example.'
    app = create_app(tmp_path, LocalProvider)
    app.testing = True
    client = app.test_client()
    headers = {'X-CSRF-Token': app.extensions['csrf_token']}
    course = client.post('/api/courses', json={'name': 'Linear Algebra'}, headers=headers).json
    response = client.post('/api/classes', data={
        'title': 'Linear algebra', 'course_id':course['id'], 'textbook_pages':'2-12', 'recording':(io.BytesIO(b'RIFF-audio'), 'lecture.wav'),
        'textbook':(io.BytesIO(pdf_bytes(15)), 'book.pdf'), 'slides':(io.BytesIO(pdf_bytes()), 'slides.pdf'),
        'board':(io.BytesIO(image_bytes()), 'board.png')}, headers=headers)
    assert response.status_code == 202
    job_id = response.json['id']
    job = wait_done(client, job_id)
    assert job['status'] == 'completed', job
    assert job['course_id'] == course['id']
    assert job['has_sources'] and job['has_transcript']
    sources = client.get(f'/api/classes/{job_id}/download/sources.json').json
    assert len(sources) == 4
    assert sources[0]['original_pdf_pages'] == list(range(2,12))
    prompt = instances[0].client.chat.completions.call_args.kwargs['messages']
    assert 'Prove this yourself' in prompt[1]['content']
    assert 'Exclude explanations explicitly deferred' in prompt[0]['content']
    saved = client.put(f'/api/classes/{job_id}/notes', json={'notes':'# My edited notes'}, headers=headers)
    assert saved.status_code == 200 and '<h1>My edited notes</h1>' in saved.json['html']
    assert client.get(f'/api/classes/{job_id}/download/notes.md').data == b'# My edited notes'
    assert client.get(f'/api/classes/{job_id}/download/provider.json').status_code == 404
    assert b'test-key-not-real' not in client.get('/api/classes').data
    app.extensions['executor'].shutdown(wait=True)


def test_missing_key_and_cross_origin_writes_are_blocked(tmp_path, monkeypatch):
    monkeypatch.delenv('SARVAM_API_KEY', raising=False)
    monkeypatch.setattr('app.load_dotenv', lambda *args, **kwargs: None)
    monkeypatch.setattr('app.dotenv_values', lambda *args, **kwargs: {})
    app = create_app(tmp_path)
    client = app.test_client()
    assert client.post('/api/classes').status_code == 403
    response = client.post('/api/classes', headers={'X-CSRF-Token':app.extensions['csrf_token']})
    assert response.status_code == 400 and 'SARVAM_API_KEY' in response.json['error']
    assert client.get('/', headers={'Host':'evil.example'}).status_code == 400
    assert client.get('/api/classes/../../.env').status_code == 404
    app.extensions['executor'].shutdown(wait=True)


def test_invalid_upload_does_not_leave_partial_class(tmp_path, monkeypatch):
    monkeypatch.setenv('SARVAM_API_KEY', 'test-key-not-real')
    app = create_app(tmp_path)
    response = app.test_client().post('/api/classes', data={'recording':(io.BytesIO(b'audio'), 'lecture.wav'),
        'textbook':(io.BytesIO(b'not-a-pdf'), 'book.pdf')}, headers={'X-CSRF-Token': app.extensions['csrf_token']})
    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []
    app.extensions['executor'].shutdown(wait=True)


def test_interrupted_job_can_resume_after_restart(tmp_path):
    folder = tmp_path / ('a' * 32); folder.mkdir()
    write_json(folder / 'job.json', {'id':folder.name, 'status':'processing'})
    app = create_app(tmp_path)
    result = app.test_client().get('/api/classes/' + folder.name).json
    assert result['status'] == 'failed' and 'restarted' in result['error']
    app.extensions['executor'].shutdown(wait=True)


def test_courses_persist_and_existing_classes_can_be_grouped(tmp_path, monkeypatch):
    monkeypatch.setenv('SARVAM_API_KEY', 'test-key-not-real')
    folder = tmp_path / ('b' * 32)
    folder.mkdir()
    original = {'id': folder.name, 'title': 'Existing class', 'status': 'completed', 'created_at': '2026-10-17'}
    write_json(folder / 'job.json', original)
    write_text(folder / 'notes.md', '# Existing notes')
    app = create_app(tmp_path)
    client = app.test_client()
    headers = {'X-CSRF-Token': app.extensions['csrf_token']}
    assert client.get('/api/courses').json == []
    assert client.post('/api/courses', json={'name': 'Math'}).status_code == 403
    for body in [[], {'name': None}, {'name': ''}, {'name': 'x' * 101}]:
        assert client.post('/api/courses', json=body, headers=headers).status_code == 400
    response = client.post('/api/courses', json={'name': '  Math  '}, headers=headers)
    assert response.status_code == 201
    course = response.json
    assert course['name'] == 'Math'
    assert client.post('/api/courses', json={'name': 'math'}, headers=headers).status_code == 409
    route = f'/api/classes/{folder.name}/course'
    assert client.patch(route, json={'course_id': course['id']}).status_code == 403
    assert client.patch(route, json={'course_id': 'missing'}, headers=headers).status_code == 400
    assert client.patch(route, json=[], headers=headers).status_code == 400
    assert client.patch(route, json={'course_id': course['id']}, headers=headers).json['course_id'] == course['id']
    assert client.get(f'/api/classes/{folder.name}').json['notes'] == '# Existing notes'
    assert client.post('/api/classes', data={'course_id': 'missing'}, headers=headers).status_code == 400
    app.extensions['executor'].shutdown(wait=True)
    restarted = create_app(tmp_path)
    client = restarted.test_client()
    assert client.get('/api/courses').json == [course]
    assert client.get('/api/classes').json[0]['course_id'] == course['id']
    response = client.patch(route, json={'course_id': ''}, headers={'X-CSRF-Token': restarted.extensions['csrf_token']})
    assert response.json['course_id'] == ''
    assert response.json['title'] == original['title']
    restarted.extensions['executor'].shutdown(wait=True)
