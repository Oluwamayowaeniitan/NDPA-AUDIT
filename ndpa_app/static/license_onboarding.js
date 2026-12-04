/* Opens the post-login NDPA onboarding/licence dialog. Author: Oluwamayowa. */
(() => {
  'use strict';
  const dialog = document.getElementById('ndpa-license-dashboard-dialog');
  if (!dialog) return;

  const required = dialog.dataset.required === 'true';
  const closeButton = dialog.querySelector('[data-license-dashboard-close]');

  if (required) {
    // The first-login profile email is required to register the trial.
    dialog.addEventListener('cancel', event => event.preventDefault());
    dialog.addEventListener('click', event => {
      if (event.target === dialog) event.preventDefault();
    });
  } else if (closeButton) {
    closeButton.addEventListener('click', () => dialog.close());
    dialog.addEventListener('click', event => {
      if (event.target === dialog) dialog.close();
    });
  }

  if (typeof dialog.showModal === 'function') {
    if (!dialog.open) dialog.showModal();
  } else {
    dialog.setAttribute('open', '');
  }

  if (required) {
    const email = dialog.querySelector('input[type="email"]');
    if (email) window.setTimeout(() => email.focus(), 50);
  }
})();
