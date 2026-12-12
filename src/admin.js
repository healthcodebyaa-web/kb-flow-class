(() => {
  'use strict';
  const $ = selector => document.querySelector(selector);
  const labels = {payment_pending_review: 'Pendiente de revisión', confirmed: 'Confirmada', cancelled: 'Eliminada'};
  const currency = value => new Intl.NumberFormat('es-CO', {style: 'currency', currency: 'COP', maximumFractionDigits: 0}).format(value);
  const date = value => new Intl.DateTimeFormat('es-CO', {dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/Bogota'}).format(new Date(value));
  let csrf = '';
  let registrations = [];
  let event = null;
  let selected = null;
  let busy = false;
  let loading = false;
  const normalize = value => String(value ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

  function node(tag, value, className) {
    const element = document.createElement(tag);
    if (value !== undefined) element.textContent = value;
    if (className) element.className = className;
    return element;
  }
  function errorAt(selector, text) {
    const element = $(selector);
    element.textContent = text;
    element.hidden = !text;
  }
  function showLogin(message = '') {
    csrf = '';
    registrations = [];
    event = null;
    selected = null;
    document.querySelectorAll('dialog[open]').forEach(dialog => dialog.close());
    $('#dashboard').hidden = true;
    $('#login-panel').hidden = false;
    $('#registrations').replaceChildren();
    $('#summaries').replaceChildren();
    $('#person-data').replaceChildren();
    $('#person-title').textContent = '';
    $('#delete-description').textContent = '';
    $('#search').value = '';
    $('#person-slot').replaceChildren();
    $('#receipt-preview').removeAttribute('src');
    $('#person-receipt').removeAttribute('href');
    $('#password-form').reset();
    errorAt('#login-error', message);
  }
  async function api(path, data) {
    const options = {credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(15000), headers: {Accept: 'application/json'}};
    if (data !== undefined) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      if (csrf) options.headers['X-CSRF-Token'] = csrf;
      options.body = JSON.stringify(data);
    }
    const response = await fetch(path, options);
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 401 && path !== '/api/admin/login') showLogin('Tu sesión terminó. Inicia sesión de nuevo.');
      throw new Error(result.error || 'No pudimos completar esta acción.');
    }
    return result;
  }
  function slotLabel(id) {
    const slot = event?.slots.find(item => item.id === id);
    return slot ? `${slot.start}–${slot.end}` : id || 'Sin asignar';
  }
  function render() {
    if (!event) return;
    $('#summaries').replaceChildren();
    for (const slot of event.slots) {
      const card = node('section', undefined, 'summary-card');
      card.append(node('h2', `${slot.start}–${slot.end}`));
      const count = node('p', slot.available, 'summary-count');
      count.append(node('small', `cupos libres de ${slot.capacity}`));
      card.append(count);
      const people = registrations.filter(person => person.slot_id === slot.id);
      const confirmed = people.filter(p => p.status === 'confirmed').length;
      const pending = people.filter(p => p.status === 'payment_pending_review').length;
      card.append(node('p', `${confirmed} ${confirmed === 1 ? 'confirmada' : 'confirmadas'} · ${pending} ${pending === 1 ? 'pendiente' : 'pendientes'}`, 'summary-detail'));
      $('#summaries').append(card);
    }
    const query = normalize($('#search').value);
    const status = $('#status-filter').value;
    const slot = $('#slot-filter').value;
    const visible = registrations.filter(person =>
      (status === 'all' || (status === 'active' ? person.status !== 'cancelled' : person.status === status)) &&
      (slot === 'all' || (slot === 'unassigned' ? !person.slot_id : person.slot_id === slot)) &&
      normalize(`${person.name} ${person.phone} ${person.code}`).includes(query));
    $('#registrations').replaceChildren();
    for (const person of visible) {
      const row = node('tr');
      const identity = node('td');
      identity.append(node('strong', person.name), node('small', person.phone), node('small', person.code));
      const statusCell = node('td');
      statusCell.append(node('span', labels[person.status] || person.status, `status-badge status-${person.status}`));
      const receiptCell = node('td');
      const receipt = node('a', 'Ver comprobante ↗', 'receipt-link');
      receipt.href = `/admin/receipts/${encodeURIComponent(person.id)}`;
      receipt.target = '_blank';
      receipt.rel = 'noopener noreferrer';
      receiptCell.append(receipt);
      const actions = node('td');
      const review = node('button', person.status === 'cancelled' ? 'Revisar / restaurar' : 'Revisar', 'admin-secondary');
      review.type = 'button';
      review.addEventListener('click', () => openPerson(person));
      actions.append(review);
      row.append(identity, node('td', slotLabel(person.slot_id)), statusCell, receiptCell, actions);
      $('#registrations').append(row);
    }
    $('#empty-list').hidden = visible.length !== 0;
    $('#roster-status').textContent = `${visible.length} ${visible.length === 1 ? 'inscripción' : 'inscripciones'} · Actualizado ${new Intl.DateTimeFormat('es-CO', {timeStyle: 'short', timeZone: 'America/Bogota'}).format(new Date())} · Se actualiza cada 15 segundos`;
  }
  function apply(data) {
    registrations = data.registrations;
    event = data.event;
    $('#event-description').textContent = `${event.date.split('-').reverse().join('/')} · ${event.location} · ${currency(event.price)}`;
    const current = $('#slot-filter').value;
    $('#slot-filter').querySelectorAll('[data-event-slot]').forEach(option => option.remove());
    for (const slot of event.slots) {
      const option = node('option', slotLabel(slot.id));
      option.value = slot.id;
      option.dataset.eventSlot = '';
      $('#slot-filter').append(option);
    }
    $('#slot-filter').value = current;
    render();
  }
  async function load() {
    if (!csrf || loading || busy) return;
    const requestSession = csrf;
    loading = true;
    $('#admin-refresh').disabled = true;
    try {
      const result = await api('/api/admin/registrations');
      if (csrf !== requestSession) return;
      apply(result);
      errorAt('#admin-message', '');
    } catch (error) {
      if (csrf === requestSession) errorAt('#admin-message', error.message);
    } finally {
      loading = false;
      $('#admin-refresh').disabled = false;
    }
  }
  function openPerson(person) {
    selected = person;
    $('#person-title').textContent = person.name;
    $('#person-data').replaceChildren();
    const details = [['Celular', person.phone], ['Código', person.code], ['Horario', slotLabel(person.slot_id)], ['Estado', labels[person.status] || person.status], ['Valor inscrito', currency(person.price)], ['Inscripción', date(person.created_at)], ['Archivo', person.receipt_original_name]];
    if (person.updated_at) details.push(['Última gestión', date(person.updated_at)]);
    for (const [label, value] of details) $('#person-data').append(node('dt', label), node('dd', value));
    const receipt = `/admin/receipts/${encodeURIComponent(person.id)}`;
    $('#person-receipt').href = receipt;
    $('#receipt-preview').hidden = !person.receipt_mime?.startsWith('image/');
    if (!$('#receipt-preview').hidden) $('#receipt-preview').src = receipt;
    else $('#receipt-preview').removeAttribute('src');
    $('#person-slot').replaceChildren();
    const placeholder = node('option', 'Selecciona un horario');
    placeholder.value = '';
    placeholder.disabled = true;
    $('#person-slot').append(placeholder);
    for (const slot of event.slots) {
      const option = node('option', `${slotLabel(slot.id)} · ${slot.available} libres`);
      option.value = slot.id;
      $('#person-slot').append(option);
    }
    $('#person-slot').value = person.slot_id || '';
    $('#confirm-person').firstChild.textContent = person.status === 'cancelled' ? 'Restaurar y confirmar cupo ' : 'Confirmar y reservar cupo ';
    $('#save-person').hidden = person.status === 'cancelled';
    $('#delete-person').hidden = person.status === 'cancelled';
    errorAt('#person-error', '');
    $('#person-dialog').showModal();
  }
  async function updatePerson(status) {
    if (busy || !selected) return;
    if (status !== 'cancelled' && !$('#person-form').reportValidity()) return;
    busy = true;
    document.querySelectorAll('#person-dialog button, #delete-dialog button').forEach(button => { button.disabled = true; });
    try {
      const data = await api(`/api/admin/registrations/${encodeURIComponent(selected.id)}/update`, {status, slot_id: $('#person-slot').value || null});
      $('#delete-dialog').close();
      $('#person-dialog').close();
      apply(data);
      errorAt('#admin-message', '');
      $('#roster-status').focus();
    } catch (error) {
      errorAt(status === 'cancelled' ? '#delete-error' : '#person-error', error.message);
    } finally {
      busy = false;
      document.querySelectorAll('#person-dialog button, #delete-dialog button').forEach(button => { button.disabled = false; });
    }
  }
  $('#login-form').addEventListener('submit', async e => {
    e.preventDefault();
    const button = e.currentTarget.querySelector('button');
    button.disabled = true;
    errorAt('#login-error', '');
    try {
      const result = await api('/api/admin/login', {password: $('#password').value});
      csrf = result.csrf;
      $('#login-form').reset();
      $('#login-panel').hidden = true;
      $('#dashboard').hidden = false;
      await load();
    } catch (error) {
      errorAt('#login-error', error.message);
    } finally { button.disabled = false; }
  });
  $('#logout').addEventListener('click', async () => {
    try { await api('/api/admin/logout', {}); showLogin(); }
    catch (error) { errorAt('#admin-message', error.message); }
  });
  $('#admin-refresh').addEventListener('click', load);
  for (const selector of ['#search', '#status-filter', '#slot-filter']) $(selector).addEventListener('input', render);
  $('#person-form').addEventListener('submit', e => { e.preventDefault(); updatePerson('confirmed'); });
  $('#save-person').addEventListener('click', () => updatePerson(selected.status));
  $('#delete-person').addEventListener('click', () => {
    $('#delete-description').textContent = `${selected.name} · ${slotLabel(selected.slot_id)}`;
    errorAt('#delete-error', '');
    $('#delete-dialog').showModal();
  });
  $('#delete-confirm').addEventListener('click', () => updatePerson('cancelled'));
  document.querySelectorAll('[data-close]').forEach(button => button.addEventListener('click', () => {
    if (!busy) document.getElementById(button.dataset.close).close();
  }));
  document.querySelectorAll('dialog').forEach(dialog => dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); }));
  $('#password-open').addEventListener('click', () => { errorAt('#password-error', ''); $('#password-form').reset(); $('#password-dialog').showModal(); });
  $('#password-form').addEventListener('submit', async e => {
    e.preventDefault();
    if ($('#new-password').value !== $('#repeat-password').value) return errorAt('#password-error', 'Las contraseñas nuevas no coinciden.');
    const button = e.currentTarget.querySelector('button');
    button.disabled = true;
    try {
      await api('/api/admin/password', {current_password: $('#current-password').value, new_password: $('#new-password').value});
      showLogin('Contraseña actualizada. Inicia sesión con tu nueva contraseña.');
    } catch (error) { errorAt('#password-error', error.message); }
    finally { button.disabled = false; }
  });
  setInterval(() => { if (!document.hidden && !document.querySelector('dialog[open]')) load(); }, 15000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !document.querySelector('dialog[open]')) load(); });
  (async () => {
    try {
      csrf = (await api('/api/admin/session')).csrf;
      $('#login-panel').hidden = true;
      $('#dashboard').hidden = false;
      await load();
    } catch { showLogin(); }
  })();
})();
