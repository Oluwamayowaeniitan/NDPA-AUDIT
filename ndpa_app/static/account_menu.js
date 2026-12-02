/* Project author: Oluwamayowa */

/* Close administrator/client account menu on click outside or Escape. */
(() => {
  'use strict';

  const menus = [...document.querySelectorAll('details.account-menu')];
  if (!menus.length) return;

  document.addEventListener('pointerdown', (event) => {
    menus.forEach((menu) => {
      if (menu.open && !menu.contains(event.target)) {
        menu.open = false;
      }
    });
  });

  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    menus.forEach((menu) => {
      if (menu.open) {
        menu.open = false;
        menu.querySelector('summary')?.focus();
      }
    });
  });

  // Keyboard users: moving focus outside the menu closes it too.
  document.addEventListener('focusin', (event) => {
    menus.forEach((menu) => {
      if (menu.open && !menu.contains(event.target)) {
        menu.open = false;
      }
    });
  });
})();
