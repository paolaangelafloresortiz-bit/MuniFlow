const menuButton = document.querySelector('.menu-toggle');
menuButton?.addEventListener('click', () => {
  const visible = document.getElementById('nav-main').classList.toggle('open');
  menuButton.setAttribute('aria-expanded', String(visible));
});

for (const button of document.querySelectorAll('.password-toggle')) {
  button.addEventListener('click', () => {
    const input = document.getElementById(button.getAttribute('aria-controls'));
    const reveal = input.type === 'password';
    input.type = reveal ? 'text' : 'password';
    button.textContent = reveal ? 'Ocultar' : 'Mostrar';
    button.setAttribute('aria-pressed', String(reveal));
  });
}

for (const select of document.querySelectorAll('[data-requires-note]')) {
  const field = select.form.elements.namedItem('observacion');
  const update = () => { field.required = select.dataset.requiresNote.split(',').includes(select.value); };
  select.addEventListener('change', update);
  update();
}

const role = document.querySelector('[data-role-select]');
if (role) {
  const label = document.querySelector('[data-worker-area]');
  const update = () => {
    label.hidden = role.value !== 'trabajador';
    label.querySelector('select').required = !label.hidden;
  };
  role.addEventListener('change', update);
  update();
}

for (const button of document.querySelectorAll('.use-sample')) {
  button.addEventListener('click', () => {
    const textarea = document.getElementById('cv-sample');
    textarea.value = button.dataset.sample;
    textarea.focus();
  });
}

const resend = document.querySelector('[data-resend]');
if (resend) {
  const end = Date.now() + Number(resend.dataset.resend) * 1000;
  const update = () => {
    const remaining = Math.max(0, Math.ceil((end - Date.now()) / 1000));
    resend.disabled = remaining > 0;
    resend.textContent = remaining ? `Reenviar código en ${remaining} s` : 'Reenviar código';
    if (remaining) setTimeout(update, 1000);
  };
  update();
}

const settings = document.body.dataset;
if (settings.deadline) {
  const clock = document.getElementById('session-status');
  const count = document.getElementById('notice-count');
  const csrfMeta = document.querySelector('meta[name=csrf-token]');
  let deadline = Number(settings.deadline);
  let offset = 0;
  let lastActivity = 0;
  let activityPending = false;
  let timer;
  let noticesTimer;

  const render = () => {
    const remaining = Math.max(0, Math.ceil(deadline - Date.now() / 1000 - offset));
    clock.hidden = remaining > Number(settings.warning);
    if (!clock.hidden) clock.textContent = remaining ? `La sesión vence por inactividad en ${remaining} s` : 'La sesión ha vencido por inactividad.';
    return remaining;
  };

  const expire = () => {
    clearInterval(timer);
    clearInterval(noticesTimer);
    window.location.replace(settings.login);
  };

  const sync = async (url, options) => {
    try {
      const response = await fetch(url, {cache: 'no-store', ...options});
      if (response.status === 401) {
        expire();
        return;
      }
      if (!response.ok) return;
      const result = await response.json();
      deadline = Math.max(deadline, result.deadline);
      offset = result.now - Date.now() / 1000;
      if (result.csrf) {
        csrfMeta.content = result.csrf;
        for (const field of document.querySelectorAll('input[type="hidden"][name$="csrf_token"]')) {
          field.value = result.csrf;
        }
      }
      if (typeof result.count === 'number') {
        count.hidden = result.count === 0;
        count.textContent = result.count > 99 ? '99+' : String(result.count);
        count.parentElement.setAttribute('aria-label', `Notificaciones, ${result.count} sin leer`);
      }
      render();
    } catch {
      // El servidor conserva la expiración aunque falle la conexión.
    }
  };

  const activity = async (event) => {
    if (!event.isTrusted || document.hidden || activityPending || Date.now() - lastActivity < 8000) return;
    lastActivity = Date.now();
    activityPending = true;
    await sync(settings.activity, {method: 'POST', headers: {'X-CSRFToken': csrfMeta.content}});
    activityPending = false;
  };
  for (const name of ['pointerdown', 'keydown', 'wheel', 'touchstart']) {
    document.addEventListener(name, activity, {passive: true});
  }
  const poll = () => sync(settings.count);
  timer = setInterval(async () => {
    if (!render() && !activityPending) await poll();
  }, 1000);
  noticesTimer = setInterval(poll, 30000);
  poll();
}
