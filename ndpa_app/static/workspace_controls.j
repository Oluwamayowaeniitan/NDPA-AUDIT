
/*
 * NDPA Audit Management Portal
 * Client workspace controls.
 *
 * 1. Show bulk-delete actions only after selection.
 * 2. Show shared deadline Save button only when changed.
 */

(() => {
  'use strict';

  const table = document.getElementById('workspace-selection-table');
  const bulkForm = document.getElementById('bulk-delete-form');
  const bulkActions = document.getElementById('workspace-bulk-actions');
  const countLabel = document.getElementById('workspace-selected-count');

  if (table && bulkForm && bulkActions && countLabel) {
    const items = [
      ...table.querySelectorAll('[data-workspace-select]')
    ];

    const selectAll = table.querySelector(
      '[data-workspace-select-all]'
    );

    const maxSelection = 100;

    function refreshSelection() {
      const chosen = items.filter(
        (checkbox) => checkbox.checked
      );

      const number = chosen.length;

      bulkActions.hidden = number === 0;
      countLabel.textContent = `${number} selected`;

      if (selectAll) {
        selectAll.checked = (
          number > 0 && number === items.length
        );

        selectAll.indeterminate = (
          number > 0 && number < items.length
        );
      }
    }

    items.forEach((item) => {
      item.addEventListener('change', () => {
        const selected = items.filter(
          (box) => box.checked
        ).length;

        if (selected > maxSelection) {
          item.checked = false;

          window.alert(
            `Select at most ${maxSelection} client workspaces at once.`
          );
        }

        refreshSelection();
      });
    });

    selectAll?.addEventListener('change', () => {
      items.forEach((item, index) => {
        item.checked = (
          selectAll.checked && index < maxSelection
        );
      });

      if (selectAll.checked && items.length > maxSelection) {
        window.alert(
          `The first ${maxSelection} workspaces have been selected. ` +
          'Delete additional workspaces in another batch.'
        );
      }

      refreshSelection();
    });

    bulkForm.addEventListener('submit', (event) => {
      const count = items.filter(
        (item) => item.checked
      ).length;

      if (
        !count ||
        count > maxSelection ||
        !window.confirm(
          `Move ${count} selected workspace(s) to Deleted Items?`
        )
      ) {
        event.preventDefault();
      }
    });

    refreshSelection();
  }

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
      const original = dateInput.dataset.initialDate || '';

      function refreshDeadline() {
        saveArea.hidden = (
          !dateInput.value ||
          dateInput.value === original
        );
      }

      dateInput.addEventListener(
        'change',
        refreshDeadline
      );

      dateInput.addEventListener(
        'input',
        refreshDeadline
      );

      refreshDeadline();
    }
  }
})();
