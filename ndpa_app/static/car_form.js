/* Project author: Oluwamayowa */

/*
 * NDPC Compliance Audit Returns
 * Auto-save questionnaire answers and organization details.
 * Save pending changes before navigating to another section.
 */

(() => {
  'use strict';

  const csrf = document.querySelector(
    'meta[name="csrf-token"]'
  )?.content;

  const container = document.getElementById('car-part-form');
  const profile = document.getElementById('car-profile-section');
  const status = document.getElementById('car-save-status');
  const profileButton = document.getElementById('save-car-profile');

  const answerBoxes = container
    ? [...container.querySelectorAll('[data-question]')]
    : [];

  let answersDirty = false;
  let profileDirty = false;

  let answerSaving = null;
  let profileSaving = null;

  let answerTimer = null;
  let profileTimer = null;

  function selectedValue(box) {
    const radios = [
      ...box.querySelectorAll('input[type="radio"]')
    ];

    if (radios.length) {
      return radios.find(
        (input) => input.checked
      )?.value || '';
    }

    const checkboxes = [
      ...box.querySelectorAll('input[type="checkbox"]')
    ];

    if (checkboxes.length) {
      return checkboxes
        .filter((input) => input.checked)
        .map((input) => input.value);
    }

    const selector = box.querySelector(
      'select[multiple]'
    );

    if (selector) {
      return [...selector.selectedOptions].map(
        (option) => option.value
      );
    }

    return '';
  }

  function refreshConditions() {
    const selections = Object.fromEntries(
      answerBoxes.map(
        (box) => [
          box.dataset.question,
          selectedValue(box)
        ]
      )
    );

    answerBoxes.forEach((box) => {
      if (box.dataset.gateId) {
        const allowed = JSON.parse(
          box.dataset.gateAllowed || '[]'
        );

        box.hidden = !allowed.includes(
          selections[box.dataset.gateId]
        );
      }

      box.querySelectorAll('[data-parent]').forEach(
        (detail) => {
          detail.hidden = (
            selections[detail.dataset.parent] !==
            detail.dataset.when
          );
        }
      );
    });
  }

  function collectAnswers() {
    const answers = {};

    answerBoxes.forEach((box) => {
      answers[box.dataset.question] = selectedValue(box);

      box.querySelectorAll('[data-detail-for]').forEach(
        (field) => {
          answers[
            field.dataset.detailFor + '__detail'
          ] = field.value.trim();
        }
      );

      box.querySelectorAll('[data-fact-for]').forEach(
        (field) => {
          answers[
            field.dataset.factFor +
            '__fact__' +
            field.dataset.factIndex
          ] = field.value.trim();
        }
      );
    });

    return answers;
  }

  async function saveAnswers() {
    if (!container || !csrf) {
      return !container;
    }

    if (answerSaving) {
      return answerSaving;
    }

    if (!answersDirty) {
      return true;
    }

    answerSaving = (async () => {
      while (answersDirty) {
        answersDirty = false;

        if (status) {
          status.textContent = 'Saving…';
        }

        try {
          const response = await fetch(
            container.dataset.saveUrl,
            {
              method: 'POST',
              credentials: 'same-origin',
              headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': csrf
              },
              body: JSON.stringify({
                answers: collectAnswers()
              })
            }
          );

          const payload = await response.json();

          if (!response.ok) {
            throw new Error(
              payload.error || 'Unable to save answers'
            );
          }
        } catch (error) {
          answersDirty = true;

          if (status) {
            status.textContent = (
              'Not saved: ' + error.message
            );
          }

          return false;
        }
      }

      if (status) {
        status.textContent = 'Saved successfully';
      }

      return true;
    })();

    try {
      return await answerSaving;
    } finally {
      answerSaving = null;
    }
  }

  async function saveProfile() {
    if (!profile || !csrf) {
      return !profile;
    }

    if (profileSaving) {
      return profileSaving;
    }

    if (!profileDirty) {
      return true;
    }

    profileSaving = (async () => {
      while (profileDirty) {
        profileDirty = false;

        const fields = Object.fromEntries(
          [
            ...profile.querySelectorAll('[data-profile]')
          ].map(
            (input) => [
              input.dataset.profile,
              input.value.trim()
            ]
          )
        );

        if (profileButton) {
          profileButton.disabled = true;
          profileButton.textContent = 'Saving…';
        }

        try {
          const response = await fetch(
            profile.dataset.saveUrl,
            {
              method: 'POST',
              credentials: 'same-origin',
              headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': csrf
              },
              body: JSON.stringify({
                fields
              })
            }
          );

          const payload = await response.json();

          if (!response.ok) {
            throw new Error(
              payload.error || 'Unable to save details'
            );
          }
        } catch (error) {
          profileDirty = true;

          if (profileButton) {
            profileButton.textContent = (
              'Save failed: ' + error.message
            );
          }

          return false;
        } finally {
          if (profileButton) {
            profileButton.disabled = false;
          }
        }
      }

      if (profileButton) {
        profileButton.textContent = 'Saved successfully';
      }

      return true;
    })();

    try {
      return await profileSaving;
    } finally {
      profileSaving = null;
    }
  }

  function changedAnswers() {
    refreshConditions();

    answersDirty = true;

    if (status) {
      status.textContent = 'Unsaved changes…';
    }

    clearTimeout(answerTimer);

    answerTimer = setTimeout(
      saveAnswers,
      650
    );
  }

  if (container) {
    container.querySelectorAll(
      'input, select'
    ).forEach((input) => {
      const eventName = [
        'checkbox',
        'radio',
        'select-multiple'
      ].includes(input.type)
        ? 'change'
        : 'input';

      input.addEventListener(
        eventName,
        changedAnswers
      );
    });

    document.getElementById(
      'save-car-now'
    )?.addEventListener('click', () => {
      clearTimeout(answerTimer);
      saveAnswers();
    });

    refreshConditions();
  }

  if (profile) {
    profile.querySelectorAll(
      '[data-profile]'
    ).forEach((input) => {
      input.addEventListener('input', () => {
        profileDirty = true;
        clearTimeout(profileTimer);
        profileTimer = setTimeout(
          saveProfile,
          900
        );
      });

      input.addEventListener('change', () => {
        profileDirty = true;
        clearTimeout(profileTimer);
        profileTimer = setTimeout(
          saveProfile,
          900
        );
      });
    });

    profileButton?.addEventListener(
      'click',
      () => {
        clearTimeout(profileTimer);
        saveProfile();
      }
    );
  }

  // Internal links, including Next and Review, wait for pending saves.
  document.querySelectorAll(
    'a[href]'
  ).forEach((link) => {
    link.addEventListener(
      'click',
      async (event) => {
        if (
          event.defaultPrevented ||
          event.button !== 0 ||
          event.ctrlKey ||
          event.metaKey ||
          event.shiftKey ||
          event.altKey
        ) {
          return;
        }

        const target = new URL(
          link.href,
          window.location.href
        );

        if (
          target.origin !== window.location.origin ||
          (
            !answersDirty &&
            !profileDirty &&
            !answerSaving &&
            !profileSaving
          )
        ) {
          return;
        }

        event.preventDefault();

        clearTimeout(answerTimer);
        clearTimeout(profileTimer);

        const profileOk = await saveProfile();
        const answersOk = await saveAnswers();

        if (profileOk && answersOk) {
          window.location.assign(target.href);
        }
      }
    );
  });

  window.addEventListener(
    'beforeunload',
    (event) => {
      if (
        answersDirty ||
        profileDirty ||
        answerSaving ||
        profileSaving
      ) {
        event.preventDefault();
        event.returnValue = '';
      }
    }
  );
})();

