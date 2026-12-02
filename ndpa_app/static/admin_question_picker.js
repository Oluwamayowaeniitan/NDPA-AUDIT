/* Project author: Oluwamayowa */

/* Navigate to an existing question without inline JavaScript (CSP-safe). */
(() => {
  'use strict';
  document.querySelectorAll('[data-question-picker]').forEach((selector) => {
    selector.addEventListener('change', () => {
      if (selector.value) window.location.assign(selector.value);
    });
  });
})();
