/* Project author: Oluwamayowa */

(() => {
  'use strict';

  const button = document.getElementById('finalSubmitBtn');
  const modal = document.getElementById('submitModal');
  const review = document.getElementById('clientReview');
  const status = document.getElementById('reviewStatus');

  if (!button || !modal || !review || !status) return;

  const successMarkup = modal.innerHTML;

  let busy = false;
  let completed = false;
  let lastFocused = null;

  const confirmationMarkup = `
    <div class="modal-card modal-confirm"
         role="dialog"
         aria-modal="true"
         aria-labelledby="confirmModalTitle"
         aria-describedby="confirmModalDescription">

      <div class="modal-icon modal-icon-question"
           aria-hidden="true">?</div>

      <span class="eyebrow">Final submission</span>

      <h2 id="confirmModalTitle">
        Ready to submit your questionnaire?
      </h2>

      <p id="confirmModalDescription">
        Please confirm that you have reviewed your answers
        and supporting evidence. After submission, your
        responses will be locked and cannot be edited.
      </p>

      <p class="notice notice-warning"
         id="confirmError"
         role="alert"
         hidden></p>

      <div class="modal-actions">
        <button type="button"
                class="button button-outline"
                id="cancelSubmission">
          Go back and review
        </button>

        <button type="button"
                class="button button-primary"
                id="approveSubmission">
          Yes, submit questionnaire
        </button>
      </div>
    </div>`;

  function showModal() {
    lastFocused = document.activeElement;
    modal.hidden = false;
    document.body.classList.add('modal-open');

    const focusTarget = modal.querySelector('button, a');

    if (focusTarget) focusTarget.focus();
  }

  function hideModal() {
    if (busy || completed) return;

    modal.hidden = true;
    document.body.classList.remove('modal-open');

    if (
      lastFocused &&
      typeof lastFocused.focus === 'function'
    ) {
      lastFocused.focus();
    }
  }

  function showConfirmation() {
    if (busy || completed) return;

    modal.innerHTML = confirmationMarkup;
    showModal();

    modal.querySelector('#cancelSubmission')
      .addEventListener('click', hideModal);

    modal.querySelector('#approveSubmission')
      .addEventListener('click', submit);
  }

  async function submit() {
    if (busy || completed) return;

    busy = true;

    const submitButton =
      modal.querySelector('#approveSubmission');

    const cancelButton =
      modal.querySelector('#cancelSubmission');

    submitButton.disabled = true;
    cancelButton.disabled = true;
    submitButton.textContent = 'Submitting…';

    button.disabled = true;
    status.textContent =
      'Submitting your questionnaire securely…';

    modal.querySelector('#confirmError').hidden = true;

    try {
      const tokenMeta = document.querySelector(
        'meta[name="csrf-token"]'
      );

      if (!tokenMeta) {
        throw new Error(
          'Security token missing. Reload and try again.'
        );
      }

      const response = await fetch(review.dataset.submitUrl, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'X-CSRF-Token': tokenMeta.content,
          'Content-Type': 'application/json'
        },
        body: '{}'
      });

      const payload = await response.json();

      if (!response.ok) {
        throw new Error(
          payload.error || 'Submission failed. Try again.'
        );
      }

      completed = true;
      modal.innerHTML = successMarkup;

      const link = modal.querySelector('#submissionLink');

      if (link && payload.redirect) {
        link.href = payload.redirect;
      }

      status.textContent =
        'Your questionnaire was submitted successfully.';

      try {
        const prefix =
          'ndpa-draft-' +
          location.pathname.split('/')[2] +
          '-';

        Object.keys(localStorage).forEach(key => {
          if (key.startsWith(prefix)) {
            localStorage.removeItem(key);
          }
        });
      } catch (_) {
        // Private browsing may disable local storage.
      }

      if (link) link.focus();

    } catch (err) {
      busy = false;
      button.disabled = false;
      submitButton.disabled = false;
      cancelButton.disabled = false;

      submitButton.textContent =
        'Yes, submit questionnaire';

      const errorMessage = err instanceof Error
        ? err.message
        : 'Submission failed. Try again.';

      const error = modal.querySelector('#confirmError');

      error.textContent = errorMessage;
      error.hidden = false;

      status.textContent = errorMessage;
    }
  }

  button.addEventListener('click', showConfirmation);

  modal.addEventListener('click', event => {
    if (event.target === modal) hideModal();
  });

  document.addEventListener('keydown', event => {
    if (modal.hidden) return;

    if (event.key === 'Escape') {
      event.preventDefault();
      hideModal();
    }

    if (event.key !== 'Tab') return;

    const controls = [
      ...modal.querySelectorAll(
        'a[href], button:not([disabled])'
      )
    ];

    if (!controls.length) return;

    const first = controls[0];
    const last = controls[controls.length - 1];

    if (
      event.shiftKey &&
      document.activeElement === first
    ) {
      event.preventDefault();
      last.focus();

    } else if (
      !event.shiftKey &&
      document.activeElement === last
    ) {
      event.preventDefault();
      first.focus();
    }
  });
})();

