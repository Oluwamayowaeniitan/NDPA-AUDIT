/* Project author: Oluwamayowa */

/* Selection controls for active and deleted assignment lists. */
(() => {
  'use strict';
  document.querySelectorAll('[data-bulk-form]').forEach((form) => {
    const table = [...document.querySelectorAll('[data-bulk-table]')]
      .find((element) => element.dataset.bulkTable === form.id);
    if (!table) return;

    const selectAll = table.querySelector('[data-select-all]');
    const items = [...table.querySelectorAll('[data-select-item]')];
    const count = form.querySelector('[data-selected-count]');
    const button = form.querySelector('[data-bulk-submit]');
    if (!selectAll || !count || !button) return;

    const refresh = () => {
      const chosen = items.filter((item) => item.checked).length;
      count.textContent = `${chosen} selected`;
      button.disabled = chosen === 0 || chosen > 100;
      selectAll.checked = chosen > 0 && chosen === items.length;
      selectAll.indeterminate = chosen > 0 && chosen < items.length;
      if (chosen > 100) {
        count.textContent += ' — maximum 100 per operation';
      }
    };

    selectAll.addEventListener('change', () => {
      items.forEach((item) => { item.checked = selectAll.checked; });
      refresh();
    });
    items.forEach((item) => item.addEventListener('change', refresh));
    form.addEventListener('submit', (event) => {
      const chosen = items.filter((item) => item.checked).length;
      if (!chosen || chosen > 100) event.preventDefault();
    });
    refresh();
  });
})();
