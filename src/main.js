(() => {
  'use strict';

  const motionToggle = document.querySelector('#motion-toggle');
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  function syncMotionPreference() {
    motionToggle.hidden = reducedMotion.matches;
  }
  syncMotionPreference();
  reducedMotion.addEventListener('change', syncMotionPreference);
  motionToggle.addEventListener('click', () => {
    const paused = document.body.classList.toggle('motion-paused');
    motionToggle.setAttribute('aria-pressed', String(paused));
    motionToggle.setAttribute('aria-label', paused ? 'Reanudar la franja en movimiento' : 'Pausar la franja en movimiento');
    motionToggle.textContent = paused ? '▷' : 'Ⅱ';
  });

  const form = document.querySelector('#registration-form');
  const receipt = document.querySelector('#receipt');
  const uploadArea = document.querySelector('#upload-area');
  const receiptLabel = document.querySelector('#receipt-label');
  const removeFile = document.querySelector('#remove-file');
  const message = document.querySelector('#form-message');
  const submit = document.querySelector('#submit-button');
  const submitLabel = document.querySelector('#submit-label');
  const refresh = document.querySelector('#refresh-slots');
  const availabilityStatus = document.querySelector('#availability-status');
  let maxReceiptBytes = 3 * 1024 * 1024;
  let slots = [];
  let loaded = false;
  let loading = false;
  let busy = false;
  let completed = false;

  function showMessage(text) {
    message.textContent = text;
    message.hidden = false;
    message.focus();
  }

  function fieldError(field, text) {
    const input = form.elements.namedItem(field);
    const error = document.getElementById(`${field}-error`);
    if (error) error.textContent = text;
    if (field === 'slot') {
      if (text) document.querySelector('#slot-field').setAttribute('aria-invalid', 'true');
      else document.querySelector('#slot-field').removeAttribute('aria-invalid');
    } else if (input) {
      if (text) input.setAttribute('aria-invalid', 'true');
      else input.removeAttribute('aria-invalid');
    }
    if (field === 'receipt') uploadArea.classList.toggle('has-error', Boolean(text));
  }

  function clearErrors() {
    for (const field of ['slot', 'name', 'phone', 'receipt', 'consent']) fieldError(field, '');
    message.hidden = true;
  }

  function syncSubmit() {
    const selected = form.querySelector('input[name="slot"]:checked');
    const selectedSlot = slots.find(slot => slot.id === selected?.value);
    submit.disabled = busy || !loaded || !selectedSlot?.open;
    submitLabel.textContent = busy ? 'Guardando inscripción…'
      : loaded && slots.every(slot => !slot.open) ? 'Sin horarios disponibles'
      : 'Reservar mi clase';
  }

  function applyEvent(event) {
    if (!Array.isArray(event.slots) || !event.slots.length) throw new Error('Availability unavailable');
    maxReceiptBytes = event.max_receipt_bytes || 3 * 1024 * 1024;
    document.querySelector('#receipt-hint').textContent = `Un solo pantallazo PNG · Máx. ${maxReceiptBytes / (1024 * 1024)} MB`;
    if (receipt.files.length) updateReceipt();
    slots = event.slots;
    loaded = true;
    for (const slot of slots) {
      const input = form.querySelector(`input[name="slot"][value="${slot.id}"]`);
      if (!input) continue;
      input.disabled = !slot.open;
      if (input.disabled) input.checked = false;
      const card = input.closest('.slot');
      const count = card.querySelector('[data-slot-count]');
      const text = slot.open ? `${slot.available} de ${slot.capacity} cupos disponibles`
        : slot.available === 0 ? 'Clase completa' : 'Inscripciones cerradas';
      if (count.textContent !== text) count.textContent = text;
      const meter = card.querySelector('meter');
      meter.max = slot.capacity;
      meter.value = slot.available;
    }
    if (event.payment_instructions) {
      document.querySelector('#payment-instructions-text').textContent = event.payment_instructions;
      document.querySelector('#payment-instructions').hidden = false;
    }
    availabilityStatus.textContent = 'Se actualizan cada 15 segundos';
    syncSubmit();
  }

  async function loadSlots() {
    if (loading || busy || completed) return;
    loading = true;
    refresh.disabled = true;
    try {
      const response = await fetch('/api/event', {
        headers: { Accept: 'application/json' },
        cache: 'no-store',
        signal: AbortSignal.timeout(12000),
      });
      if (!response.ok) throw new Error('Availability unavailable');
      applyEvent(await response.json());
    } catch {
      availabilityStatus.textContent = loaded
        ? 'No se pudo actualizar. Los cupos se verifican al enviar.'
        : 'No pudimos consultar los cupos. Pulsa Actualizar.';
    } finally {
      loading = false;
      refresh.disabled = false;
    }
  }

  form.querySelectorAll('input[name="slot"]').forEach(input => {
    input.addEventListener('change', () => {
      fieldError('slot', '');
      syncSubmit();
    });
  });
  refresh.addEventListener('click', loadSlots);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) loadSlots();
  });
  window.addEventListener('focus', loadSlots);
  const poll = setInterval(() => {
    if (!document.hidden) loadSlots();
  }, 15000);

  function updateReceipt() {
    const file = receipt.files[0];
    fieldError('receipt', '');
    receipt.setCustomValidity('');
    if (receipt.files.length > 1) {
      fieldError('receipt', 'Adjunta un solo pantallazo PNG.');
      receipt.setCustomValidity('Selecciona un solo archivo.');
    } else if (file && file.size > maxReceiptBytes) {
      fieldError('receipt', `El archivo supera los ${maxReceiptBytes / (1024 * 1024)} MB. Elige uno más pequeño.`);
      receipt.setCustomValidity(`El comprobante debe pesar como máximo ${maxReceiptBytes / (1024 * 1024)} MB.`);
    } else if (file && !/\.png$/i.test(file.name)) {
      fieldError('receipt', 'Adjunta un solo pantallazo PNG.');
      receipt.setCustomValidity('Elige un pantallazo PNG.');
    }
    receiptLabel.textContent = file ? file.name : 'Adjunta tu pantallazo PNG';
    uploadArea.classList.toggle('has-file', Boolean(file));
    uploadArea.querySelector('.upload-check').textContent = file ? '✓' : '+';
    removeFile.hidden = !file;
  }

  receipt.addEventListener('change', updateReceipt);
  removeFile.addEventListener('click', () => {
    receipt.value = '';
    updateReceipt();
    receipt.focus();
  });
  for (const event of ['dragenter', 'dragover']) {
    uploadArea.addEventListener(event, () => uploadArea.classList.add('is-dragging'));
  }
  for (const event of ['dragleave', 'drop']) {
    uploadArea.addEventListener(event, () => uploadArea.classList.remove('is-dragging'));
  }
  for (const field of ['name', 'phone', 'consent']) {
    form.elements.namedItem(field).addEventListener('input', () => fieldError(field, ''));
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    clearErrors();
    if (!form.reportValidity() || busy || !loaded) return;
    const selected = form.querySelector('input[name="slot"]:checked');
    if (!slots.find(slot => slot.id === selected?.value)?.open) {
      fieldError('slot', 'Elige un horario disponible.');
      return;
    }
    const data = new FormData(form);
    busy = true;
    syncSubmit();
    form.setAttribute('aria-busy', 'true');
    form.querySelectorAll('input, button').forEach(input => { input.disabled = true; });
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 60000);
    try {
      const response = await fetch('/api/registrations', {
        method: 'POST', body: data, signal: controller.signal,
        headers: { Accept: 'application/json' },
      });
      const result = await response.json();
      if (!response.ok) {
        for (const [field, text] of Object.entries(result.fields || {})) fieldError(field, text);
        showMessage(result.error || 'No pudimos guardar tu inscripción. Inténtalo de nuevo.');
        return;
      }
      completed = true;
      clearInterval(poll);
      document.querySelector('#confirmation-code').textContent = result.code;
      document.querySelector('#confirmation-slot').textContent = `Clase de ${result.slot.start} a ${result.slot.end}`;
      document.querySelector('#form-panel').hidden = true;
      const success = document.querySelector('#success-panel');
      success.hidden = false;
      success.focus();
      form.reset();
      updateReceipt();
    } catch (error) {
      showMessage(error.name === 'AbortError'
        ? 'No pudimos confirmar la respuesta a tiempo. Si tu inscripción ya quedó guardada, te lo indicaremos al volver a enviarla.'
        : 'No pudimos confirmar el envío. Revisa tu conexión e inténtalo de nuevo.');
    } finally {
      clearTimeout(timer);
      busy = false;
      form.removeAttribute('aria-busy');
      form.querySelectorAll('input, button').forEach(input => { input.disabled = false; });
      if (!completed) {
        syncSubmit();
        await loadSlots();
      }
    }
  });

  syncSubmit();
  loadSlots();
})();
