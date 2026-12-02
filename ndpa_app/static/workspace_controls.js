/* Project author: Oluwamayowa */

/*
 * NDPA Audit Management Portal
 *
 * Workspace dashboard:
 * - Click anywhere on a workspace row to open it.
 * - Preserve checkbox selection without navigation.
 * - Select all/deselect all functionality.
 * - Show bulk-delete controls only when selected.
 *
 * Workspace details:
 * - Show Save deadline only when the date changes.
 */

(() => {
  'use strict';

  const table = document.getElementById(
    'workspace-selection-table'
  );

  const form = document.getElementById(
    'workspace-selection-form'
  );

  // -------------------------------------
  // 1. Clickable workspace rows
  // -------------------------------------

  if (table) {
    table.addEventListener('click', (event) => {
      const target = event.target;

      if (!(target instanceof Element)) {
        return;
      }

      const row = target.closest(
        'tr[data-workspace-url]'
      );

      if (!row) {
        return;
      }

      // Do not navigate when the user clicks
      // a checkbox, a button or another link.
      if (
        target.closest(
          'input, button, a, select, textarea, label, summary'
        )
      ) {
        return;
      }

      const destination = row.dataset.workspaceUrl;

      if (destination) {
        window.location.assign(destination);
      }
    });

    // Keyboard accessibility:
    // Enter or Space on a focused row opens it.
    // Keyboard interaction with a checkbox
    // or View link retains its normal behavior.

    table.addEventListener('keydown', (event) => {
      if (
        event.key !== 'Enter' &&
        event.key !== ' '
      ) {
        return;
      }

      const row = event.target.closest(
        'tr[data-workspace-url]'
      );

      if (!row || event.target !== row) {
        return;
      }

      const destination = row.dataset.workspaceUrl;

      if (destination) {
        event.preventDefault();
        window.location.assign(destination);
      }
    });
  }

  // -------------------------------------
  // 2. Bulk selection and Select All
  // -------------------------------------

  if (form && table) {
    const items = Array.from(
      table.querySelectorAll(
        'input[data-workspace-select]'
      )
    );

    const selectAll = table.querySelector(
      'input[data-workspace-select-all]'
    );

    const actions = document.getElementById(
      'workspace-bulk-actions'
    );

    const count = document.getElementById(
      'workspace-selected-count'
    );

    const maxSelected = 100;

    function refreshSelection() {
      const selected = items.filter(
        item => item.checked
      ).length;

      if (count) {
        count.textContent = `${selected} selected`;
      }

      if (actions) {
        actions.classList.toggle(
          'is-visible',
          selected > 0
        );
      }

      if (selectAll) {
        selectAll.checked = (
          selected > 0 &&
          selected === items.length
        );

        selectAll.indeterminate = (
          selected > 0 &&
          selected < items.length
        );
      }

      items.forEach((item) => {
        const row = item.closest('tr');

        if (row) {
          row.classList.toggle(
            'workspace-row-selected',
            item.checked
          );
        }
      });
    }

    items.forEach((item) => {
      item.addEventListener('change', () => {
        const selected = items.filter(
          checkbox => checkbox.checked
        ).length;

        if (selected > maxSelected) {
          item.checked = false;

          window.alert(
            `Select no more than ${maxSelected} workspaces in one batch.`
          );
        }

        refreshSelection();
      });
    });

    if (selectAll) {
      selectAll.addEventListener('change', () => {
        const shouldSelect = selectAll.checked;

        items.forEach((item, index) => {
          item.checked = (
            shouldSelect &&
            index < maxSelected
          );
        });

        if (
          shouldSelect &&
          items.length > maxSelected
        ) {
          window.alert(
            `The first ${maxSelected} workspaces have been selected. ` +
            'Select the remaining workspaces in another batch.'
          );
        }

        refreshSelection();
      });
    }

    form.addEventListener('submit', (event) => {
      const selected = items.filter(
        item => item.checked
      ).length;

      if (
        selected === 0 ||
        selected > maxSelected ||
        !window.confirm(
          `Move ${selected} selected workspace(s) to Deleted Items?`
        )
      ) {
        event.preventDefault();
      }
    });

    refreshSelection();
  }

  // -------------------------------------
  // 3. Shared deadline control
  // -------------------------------------

  const deadlineForm = document.querySelector(
    '[data-shared-deadline-form]'
  );

  if (deadlineForm) {
    const dateInput = deadlineForm.querySelector(
      'input[name="due_date"]'
    );

    const saveArea = document.getElementById(
      'workspace-deadline-save'
    );

    if (dateInput && saveArea) {
      const initialValue =
        dateInput.dataset.initialDate || '';

      function updateDeadlineButton() {
        saveArea.hidden = (
          !dateInput.value ||
          dateInput.value === initialValue
        );
      }

      dateInput.addEventListener(
        'change',
        updateDeadlineButton
      );

      dateInput.addEventListener(
        'input',
        updateDeadlineButton
      );

      updateDeadlineButton();
    }
  }
})();

