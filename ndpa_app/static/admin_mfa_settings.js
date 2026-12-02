/* Project author: Oluwamayowa */

/*
 * NDPA Technical Audit Portal
 * Administrator 2FA settings
 *
 * Show verification email field only when
 * Email OTP is selected.
 */

(() => {
  'use strict';

  const method = document.getElementById('mfa-method');
  const wrapper = document.getElementById('mfa-email-field');
  const email = document.getElementById('mfa-verification-email');

  // Selection form is absent when 2FA is enabled or pending.
  if (!method || !wrapper || !email) {
    return;
  }

  function updateEmailField() {
    const useEmail = method.value === 'email';

    wrapper.hidden = !useEmail;
    email.disabled = !useEmail;
    email.required = useEmail;

    if (!useEmail) {
      email.value = '';
      email.setCustomValidity('');
    }
  }

  method.addEventListener('change', updateEmailField);

  updateEmailField();
})();
