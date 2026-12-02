/* License activation and support dialogs. Project author: Oluwamayowa. */
(() => {
  'use strict';

  const openDialog = dialog => {
    if (!dialog) return;
    if (typeof dialog.showModal === 'function') {
      if (!dialog.open) dialog.showModal();
    } else {
      dialog.setAttribute('open', '');
    }
  };

  const closeDialog = dialog => {
    if (!dialog) return;
    if (typeof dialog.close === 'function' && dialog.open) {
      dialog.close();
    } else {
      dialog.removeAttribute('open');
    }
  };

  const bindDialogDismissal = dialog => {
    if (!dialog) return;
    dialog.addEventListener('click', event => {
      if (event.target === dialog) closeDialog(dialog);
    });
  };

  const setFeedback = (element, message, type = 'info') => {
    if (!element) return;
    element.textContent = message || '';
    element.classList.remove('is-error', 'is-success', 'is-info');
    if (message) {
      element.classList.add(`is-${type}`);
      element.hidden = false;
    } else {
      element.hidden = true;
    }
  };

  const postFormForJson = async form => {
    const response = await fetch(form.action, {
      method: 'POST',
      body: new FormData(form),
      credentials: 'same-origin',
      headers: {
        'Accept': 'application/json',
        'X-Requested-With': 'XMLHttpRequest'
      }
    });

    let payload;
    try {
      payload = await response.json();
    } catch (_) {
      throw new Error('The server returned an unexpected response. Your session may have expired; refresh the page and sign in again.');
    }

    if (!response.ok || !payload || payload.ok !== true) {
      throw new Error((payload && (payload.error || payload.message)) || 'The request could not be completed. Please try again.');
    }
    return payload;
  };

  // Existing customer-support dialog.
  const supportDialog = document.getElementById('licensing-support-dialog');
  if (supportDialog) {
    const supportOpen = document.querySelector('[data-license-open-support]');
    const supportClose = supportDialog.querySelector('[data-license-close-support]');
    if (supportOpen) supportOpen.addEventListener('click', () => openDialog(supportDialog));
    if (supportClose) supportClose.addEventListener('click', () => closeDialog(supportDialog));
    bindDialogDismissal(supportDialog);
  }

  // License-key challenge and immediate OTP popup.
  const challengeForm = document.querySelector('[data-license-challenge-form]');
  const otpDialog = document.getElementById('license-otp-dialog');
  const activateForm = document.querySelector('[data-license-activate-form]');

  if (!otpDialog || !challengeForm || !activateForm) return;

  const challengeFeedback = document.querySelector('[data-license-challenge-feedback]');
  const challengeSubmit = challengeForm.querySelector('[data-license-challenge-submit]');
  const otpFeedback = otpDialog.querySelector('[data-license-otp-feedback]');
  const otpMessage = otpDialog.querySelector('[data-license-otp-message]');
  const otpInput = otpDialog.querySelector('#license-otp-input');
  const activateSubmit = activateForm.querySelector('[data-license-activate-submit]');
  const otpOpenButton = document.querySelector('[data-license-open-otp]');

  const showOtpDialog = message => {
    if (otpMessage && message) otpMessage.textContent = message;
    if (otpOpenButton) otpOpenButton.hidden = false;
    setFeedback(otpFeedback, '', 'info');
    openDialog(otpDialog);
    if (otpInput) {
      otpInput.value = '';
      window.setTimeout(() => otpInput.focus(), 50);
    }
  };

  const otpCloseButtons = otpDialog.querySelectorAll('[data-license-close-otp]');
  otpCloseButtons.forEach(button => button.addEventListener('click', () => closeDialog(otpDialog)));
  bindDialogDismissal(otpDialog);

  if (otpOpenButton) otpOpenButton.addEventListener('click', () => openDialog(otpDialog));

  challengeForm.addEventListener('submit', async event => {
    event.preventDefault();
    setFeedback(challengeFeedback, 'Checking the license key and requesting your verification code…', 'info');
    if (challengeSubmit) challengeSubmit.disabled = true;

    try {
      const result = await postFormForJson(challengeForm);
      setFeedback(challengeFeedback, '', 'info');
      showOtpDialog(result.message || 'A six-digit verification code has been sent to the registered license administrator email. Enter it below to continue.');
    } catch (error) {
      setFeedback(challengeFeedback, error.message || 'The verification code could not be sent. Please try again.', 'error');
    } finally {
      if (challengeSubmit) challengeSubmit.disabled = false;
    }
  });

  activateForm.addEventListener('submit', async event => {
    event.preventDefault();
    const code = (otpInput && otpInput.value || '').trim();
    if (!/^\d{6}$/.test(code)) {
      setFeedback(otpFeedback, 'Enter the six-digit verification code from your email.', 'error');
      if (otpInput) otpInput.focus();
      return;
    }

    setFeedback(otpFeedback, 'Verifying your code and activating the license…', 'info');
    if (activateSubmit) activateSubmit.disabled = true;

    let activated = false;
    try {
      const result = await postFormForJson(activateForm);
      activated = true;
      setFeedback(otpFeedback, result.message || 'Your license has been activated successfully. Refreshing your subscription details…', 'success');
      if (activateSubmit) activateSubmit.textContent = 'Activated';
      window.setTimeout(() => window.location.reload(), 1300);
    } catch (error) {
      setFeedback(otpFeedback, error.message || 'The code could not be verified. Check it and try again.', 'error');
    } finally {
      if (!activated && activateSubmit) activateSubmit.disabled = false;
    }
  });

  // If the page was refreshed while an OTP challenge is pending, reopen it.
  if (otpDialog.dataset.autoOpen === 'true') {
    if (otpOpenButton) otpOpenButton.hidden = false;
    showOtpDialog('A six-digit verification code has already been sent to the registered license administrator email. Enter it below to continue.');
  }
})();
