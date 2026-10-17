const $ = (id) => document.getElementById(id);
const csrf = document.querySelector('meta[name="csrf-token"]').content;
let currentId = null;
let pollTimer;
let dirty = false;
let currentNotes = '';
let courses = [], jobs = [];
let library = 'courses';
let configured = false;

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {...options, headers: {'X-CSRF-Token': csrf, ...options.headers}});
  } catch {
    throw new Error('Cannot reach the local Classnote server. Start it with .venv/bin/python app.py in note_taker, then refresh this page and reselect your files.');
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'The request failed. Please try again.');
  return data;
}
function notice(message) { $('notice').textContent = message; $('notice').hidden = !message; }
function renderMath() {
  if (window.renderMathInElement) window.renderMathInElement($('notes-content'), {
    delimiters: [{left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false}], throwOnError:false, trust:false,
  });
}
function setEditing(value) {
  $('notes-editor').hidden = !value;
  $('notes-content').hidden = value;
  $('save').hidden = !value;
  $('read-tab').classList.toggle('active', !value);
  $('edit-tab').classList.toggle('active', value);
}
function canLeave() { return !dirty || window.confirm('Leave without saving your edits?'); }
function courseFor(id) { return courses.find(course => course.id === id); }
function courseOptions(select, value = select.value) {
  select.replaceChildren(new Option('Unfiled', ''));
  courses.forEach(course => select.add(new Option(course.name, course.id)));
  select.value = value || '';
}
function formError(id, message = '') { $(id).textContent = message; $(id).hidden = !message; }
async function refreshLibrary() {
  [jobs, courses] = await Promise.all([api('/api/classes'), api('/api/courses')]);
  renderLibrary();
  courseOptions($('class-course'));
  courseOptions($('job-course'), jobs.find(job => job.id === currentId)?.course_id);
}
function navigate(destination) {
  if (!canLeave()) return;
  clearTimeout(pollTimer); currentId = null; dirty = false; library = destination;
  localStorage.removeItem('classnote.current');
  $('search').value = ''; notice('');
  $('library-view').hidden = false; $('job-view').hidden = true;
  renderLibrary();
  refreshLibrary().catch(error => notice(error.message));
}
function renderLibrary() {
  $('course-nav').replaceChildren();
  courses.forEach(course => {
    const button = document.createElement('button'); button.className = 'nav-item course-nav-item';
    const dot = document.createElement('span'); dot.className = `course-dot color-${course.color}`;
    const name = document.createElement('span'); name.textContent = course.name;
    button.append(dot, name); button.classList.toggle('selected', library === course.id);
    button.addEventListener('click', () => navigate(course.id)); $('course-nav').append(button);
  });
  $('courses-home').classList.toggle('selected', library === 'courses');
  $('all-classes').classList.toggle('selected', library === 'all');
  $('library-title').textContent = library === 'courses' ? 'Courses' : library === 'all' ? 'All classes' : courseFor(library)?.name || 'Unfiled';
  $('library-add').textContent = library === 'courses' ? '+ New course' : '+ New class';
  const query = $('search').value.trim().toLowerCase();
  const grid = $('library-grid'); grid.replaceChildren();
  const addCard = (title, detail, color, kind, action) => {
    const button = document.createElement('button'); button.className = `library-card ${kind} color-${color}`;
    const titleNode = document.createElement('strong'); titleNode.textContent = title;
    const footer = document.createElement('span'); footer.className = 'card-footer';
    const meta = document.createElement('small'); meta.textContent = detail;
    const arrow = document.createElement('span'); arrow.className = 'card-arrow'; arrow.textContent = '↗'; arrow.setAttribute('aria-hidden', 'true');
    footer.append(meta, arrow); button.append(titleNode, footer); button.addEventListener('click', action); grid.append(button);
  };
  if (library === 'courses') {
    const folders = [...courses];
    if (jobs.some(job => !job.course_id)) folders.push({id:'', name:'Unfiled', color:5});
    folders.filter(course => course.name.toLowerCase().includes(query)).forEach(course => {
      const count = jobs.filter(job => (job.course_id || '') === course.id).length;
      addCard(course.name, `${count} ${count === 1 ? 'class' : 'classes'}`, course.color, 'folder-card', () => navigate(course.id));
    });
  }
  if (library !== 'courses' || query) {
    jobs.filter(job => (library === 'all' || library === 'courses' || (job.course_id || '') === library) && job.title.toLowerCase().includes(query)).forEach(job => {
      const date = new Date(job.created_at).toLocaleDateString(undefined, {month:'short',day:'numeric'});
      const status = job.status === 'completed' ? '' : job.status === 'failed' ? ' · Needs attention' : ' · Processing';
      const course = courseFor(job.course_id);
      addCard(job.title, `${(library === 'all' || library === 'courses') ? (course?.name || 'Unfiled') + ' · ' : ''}${date}${status}`, course?.color ?? 5, 'note-card', () => { if (canLeave()) openJob(job.id); });
    });
  }
  $('library-empty').hidden = grid.children.length > 0;
  $('library-empty').textContent = query ? 'No matches.' : library === 'courses' ? 'No courses yet.' : 'No classes yet.';
}
function showUpload() {
  if (!canLeave()) return;
  $('add-menu').hidden = true; $('add-button').setAttribute('aria-expanded', 'false');
  $('class-form').reset(); formError('upload-error');
  courseOptions($('class-course'), courseFor(library)?.id || jobs.find(job => job.id === currentId)?.course_id || '');
  for (const name of ['recording','textbook','slides','board']) $(name).dispatchEvent(new Event('change'));
  $('class-dialog').showModal();
}
function showCourse() {
  $('add-menu').hidden = true; $('add-button').setAttribute('aria-expanded', 'false');
  $('course-form').reset(); formError('course-error'); $('course-dialog').showModal();
}
async function openJob(id) {
  clearTimeout(pollTimer); currentId = id; dirty = false; currentNotes = ''; setEditing(false);
  localStorage.setItem('classnote.current', id);
  $('class-dialog').close(); $('library-view').hidden = true; $('job-view').hidden = false;
  $('notes-panel').hidden = true; $('save-status').textContent = ''; notice('');
  await pollJob(id);
  refreshLibrary().catch((error) => notice(error.message));
}
async function pollJob(id) {
  try {
    const job = await api(`/api/classes/${id}`);
    if (id !== currentId) return;
    $('job-title').textContent = job.title;
    courseOptions($('job-course'), job.course_id);
    const files = [job.audio, ...job.documents];
    $('job-subtitle').textContent = `${files.length} source ${files.length === 1 ? 'file' : 'files'} · Notes in ${job.notes_language}`;
    const complete = job.status === 'completed', failed = job.status === 'failed';
    $('progress-panel').hidden = complete; $('notes-panel').hidden = !complete;
    $('failure').hidden = !failed; $('spinner').hidden = failed;
    $('processing-hint').hidden = failed;
    $('progress-message').textContent = failed ? 'Your class needs attention' : job.message;
    $('progress').value = job.progress;
    $('failure-message').textContent = job.error || '';
    const stages = ['transcribing','extracting','writing','reviewing'];
    document.querySelectorAll('.steps li').forEach((item) => {
      item.classList.toggle('done', stages.indexOf(item.dataset.stage) < stages.indexOf(job.stage));
      item.classList.toggle('current', item.dataset.stage === job.stage);
    });
    $('source-links').replaceChildren();
    for (const [available, file, label] of [[job.has_transcript,'transcript.md','↓ Transcript'],[job.has_sources,'sources.json','↓ Converted sources'],[failed && job.has_draft,'draft.md','↓ Draft (not reviewed)']]) {
      if (!available) continue;
      const link = document.createElement('a'); link.href = `/api/classes/${id}/download/${file}`; link.textContent = label;
      $('source-links').append(link);
    }
    if (complete) {
      currentNotes = job.notes; $('notes-editor').value = job.notes;
      $('notes-content').innerHTML = job.html; renderMath();
      $('download').href = `/api/classes/${id}/download/notes.md`;
      refreshLibrary().catch(() => {});
    } else if (!failed) {
      pollTimer = setTimeout(() => pollJob(id), 2500);
    } else refreshLibrary().catch(() => {});
  } catch (error) {
    if (id !== currentId) return;
    notice(`${error.message} Your saved work remains on this computer.`);
    pollTimer = setTimeout(() => pollJob(id), 8000);
  }
}

for (const name of ['recording','textbook','slides','board']) {
  const input = $(name), zone = document.querySelector(`[data-upload="${name}"]`);
  const initial = $(`${name}-files`).textContent;
  const display = () => { $(`${name}-files`).textContent = input.files.length
    ? Array.from(input.files).map(file => `${file.name} (${(file.size / 1024 / 1024).toFixed(1)} MB)`).join(' · ') : initial; };
  input.addEventListener('change', display);
  zone.addEventListener('dragover', (event) => { event.preventDefault(); zone.classList.add('dragging'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('dragging'));
  zone.addEventListener('drop', (event) => {
    event.preventDefault(); zone.classList.remove('dragging');
    if (!input.multiple && event.dataTransfer.files.length > 1) return formError('upload-error', 'Choose one file for this upload.');
    input.files = event.dataTransfer.files; display();
  });
}
$('class-form').addEventListener('submit', async (event) => {
  event.preventDefault(); formError('upload-error');
  $('generate').disabled = true; $('generate').textContent = 'Uploading…';
  $('class-dialog').dataset.uploading = 'true';
  try {
    const job = await api('/api/classes', {method:'POST', body:new FormData(event.target)});
    await openJob(job.id);
  } catch (error) { formError('upload-error', error.message); }
  finally { $('class-dialog').dataset.uploading = ''; $('generate').disabled = !configured; $('generate').textContent = 'Create notes ↗'; }
});
$('retry').addEventListener('click', async () => {
  $('retry').disabled = true; notice('');
  try { await api(`/api/classes/${currentId}/retry`, {method:'POST'}); await pollJob(currentId); }
  catch (error) { notice(error.message); }
  finally { $('retry').disabled = false; }
});
$('new-class').addEventListener('click', showUpload);
$('new-course').addEventListener('click', showCourse);
$('inline-course').addEventListener('click', showCourse);
$('courses-home').addEventListener('click', () => navigate('courses'));
$('all-classes').addEventListener('click', () => navigate('all'));
$('back-library').addEventListener('click', () => navigate(jobs.find(job => job.id === currentId)?.course_id || 'all'));
$('library-add').addEventListener('click', () => library === 'courses' ? showCourse() : showUpload());
$('search').addEventListener('input', () => {
  if (currentId) {
    if (!canLeave()) return;
    clearTimeout(pollTimer); currentId = null; dirty = false; library = 'all';
    localStorage.removeItem('classnote.current'); $('job-view').hidden = true; $('library-view').hidden = false;
  }
  renderLibrary();
});
$('add-button').addEventListener('click', () => {
  $('add-menu').hidden = !$('add-menu').hidden;
  $('add-button').setAttribute('aria-expanded', String(!$('add-menu').hidden));
});
document.addEventListener('click', event => {
  if (!event.target.closest('.add-control')) { $('add-menu').hidden = true; $('add-button').setAttribute('aria-expanded', 'false'); }
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') { $('add-menu').hidden = true; $('add-button').setAttribute('aria-expanded', 'false'); }
});
$('class-dialog').addEventListener('cancel', event => { if ($('class-dialog').dataset.uploading) event.preventDefault(); });
document.querySelectorAll('[data-close]').forEach(button => button.addEventListener('click', () => {
  if (!$(button.dataset.close).dataset.uploading) $(button.dataset.close).close();
}));
$('course-form').addEventListener('submit', async event => {
  event.preventDefault(); formError('course-error'); $('create-course').disabled = true;
  try {
    const course = await api('/api/courses', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name:$('course-name').value})});
    await refreshLibrary(); $('course-dialog').close();
    if ($('class-dialog').open) $('class-course').value = course.id;
    else navigate(course.id);
  } catch (error) { formError('course-error', error.message); }
  finally { $('create-course').disabled = false; }
});
$('job-course').addEventListener('change', async () => {
  const id = currentId; $('job-course').disabled = true;
  try {
    await api(`/api/classes/${id}/course`, {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({course_id:$('job-course').value})});
    notice(''); await refreshLibrary();
  } catch (error) { notice(error.message); courseOptions($('job-course'), jobs.find(job => job.id === id)?.course_id); }
  finally { $('job-course').disabled = false; }
});
$('edit-tab').addEventListener('click', () => setEditing(true));
$('read-tab').addEventListener('click', () => {
  if (dirty) return notice('Save your changes to update the reading view.');
  notice(''); setEditing(false); renderMath();
});
$('notes-editor').addEventListener('input', () => {
  dirty = $('notes-editor').value !== currentNotes;
  $('save-status').textContent = dirty ? 'Unsaved changes' : '';
});
$('save').addEventListener('click', async () => {
  $('save').disabled = true; notice('');
  const id = currentId, text = $('notes-editor').value;
  try {
    const result = await api(`/api/classes/${id}/notes`, {method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({notes:text})});
    if (id !== currentId) return;
    currentNotes = text; dirty = $('notes-editor').value !== text;
    $('notes-content').innerHTML = result.html; renderMath();
    $('save-status').textContent = dirty ? 'Unsaved changes' : 'Saved';
  } catch (error) { notice(error.message); }
  finally { $('save').disabled = false; }
});
window.addEventListener('beforeunload', (event) => { if (dirty) {event.preventDefault(); event.returnValue = '';} });
async function init() {
  try {
    const config = await api('/api/config'); configured = config.configured; $('setup').hidden = configured; $('generate').disabled = !configured;
    await refreshLibrary();
    const previous = localStorage.getItem('classnote.current');
    if (previous && jobs.some(job => job.id === previous)) await openJob(previous);
    else renderLibrary();
  } catch (error) { notice(error.message); }
}
init();
