(() => {
    const menu = document.querySelector('[data-notification-menu]');
    const button = menu?.querySelector('[data-notification-button]');
    const panel = menu?.querySelector('[data-notification-panel]');
    const closeButton = menu?.querySelector('[data-notification-close]');
    if (!menu || !button || !panel || !closeButton) {
        return;
    }

    const setOpen = (isOpen) => {
        panel.hidden = !isOpen;
        button.setAttribute('aria-expanded', String(isOpen));
    };

    button.addEventListener('click', () => setOpen(panel.hidden));
    closeButton.addEventListener('click', () => {
        setOpen(false);
        button.focus();
    });
    menu.addEventListener('click', (event) => {
        if (event.target.closest('.notification-item')) {
            setOpen(false);
        }
    });
    document.addEventListener('click', (event) => {
        if (!menu.contains(event.target)) {
            setOpen(false);
        }
    });
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && !panel.hidden) {
            setOpen(false);
            button.focus();
        }
    });

    const storageKey = `dashboard-notification-count:${button.dataset.user || 'guest'}`;
    const countElement = button.querySelector('.notification-count');
    const notificationList = panel.querySelector('.notification-list');
    const notificationSummary = panel.querySelector('[data-notification-summary]');
    const suggestionEndpoint = button.dataset.suggestionsUrl;
    let totalCount = Number.parseInt(button.dataset.count, 10) || 0;
    let suggestionCount = Number.parseInt(button.dataset.suggestionCount, 10) || 0;
    let previousCount = null;

    try {
        const storedCount = window.sessionStorage.getItem(storageKey);
        if (storedCount !== null) {
            previousCount = Number.parseInt(storedCount, 10);
        }
        window.sessionStorage.setItem(storageKey, String(totalCount));
    } catch (error) {
        console.warn('Could not persist dashboard notification count.', error);
    }

    const ringBell = () => {
        button.classList.add('is-ringing');
        button.querySelector('.notification-bell').addEventListener(
            'animationend',
            () => button.classList.remove('is-ringing'),
            { once: true },
        );
    };

    if (previousCount !== null && totalCount > previousCount) {
        ringBell();
    }

    if (!suggestionEndpoint || !notificationList || !countElement) {
        return;
    }

    const createSuggestionItem = (item, isCardItem = false) => {
        const anchor = document.createElement('a');
        anchor.href = item.url;
        if (item.kind === 'admin') {
            anchor.dataset.adminNotificationId = String(item.id);
        } else {
            anchor.dataset.driverSuggestionId = String(item.id);
        }

        if (isCardItem) {
            anchor.className = 'alert blue-alert';
            const icon = document.createElement('span');
            icon.textContent = '✎';
            const content = document.createElement('div');
            const title = document.createElement('strong');
            const detail = document.createElement('small');
            title.textContent = item.title;
            detail.textContent = item.detail;
            content.append(title, detail);
            anchor.append(icon, content);
        } else {
            anchor.className = 'notification-item';
            const icon = document.createElement('span');
            icon.className = 'notification-item-icon blue-alert';
            icon.textContent = '✎';
            const content = document.createElement('span');
            const title = document.createElement('strong');
            const detail = document.createElement('small');
            title.textContent = item.title;
            detail.textContent = item.detail;
            content.append(title, detail);
            anchor.append(icon, content);
        }

        return anchor;
    };

    const refreshDriverSuggestions = async () => {
        const response = await fetch(suggestionEndpoint, {
            headers: { Accept: 'application/json' },
            cache: 'no-store',
            credentials: 'same-origin',
        });
        if (!response.ok) {
            throw new Error(`Notification refresh failed with status ${response.status}.`);
        }
        const data = await response.json();
        if (!Number.isInteger(data.count) || !Array.isArray(data.items)) {
            throw new Error('Notification refresh returned an invalid response.');
        }

        const previousTotalCount = totalCount;
        const oldSuggestionCount = suggestionCount;
        totalCount = Math.max(0, totalCount - oldSuggestionCount + data.count);
        suggestionCount = data.count;
        button.dataset.count = String(totalCount);
        button.dataset.suggestionCount = String(suggestionCount);
        countElement.textContent = String(totalCount);
        button.setAttribute('aria-label', `Mở thông báo, ${totalCount} mục cần chú ý`);
        button.classList.toggle('notification-clear', totalCount === 0);

        const oldNotificationSuggestions = [
            ...notificationList.querySelectorAll('[data-driver-suggestion-id],[data-admin-notification-id]'),
        ];
        const visibleNotificationCount = notificationList.querySelectorAll('.notification-item').length;
        oldNotificationSuggestions.forEach((item) => item.remove());
        notificationList.querySelector('.notification-empty')?.remove();

        for (const item of [...data.items].reverse()) {
            const el = createSuggestionItem(item);
            if (item.kind === 'admin') { el.dataset.adminNotificationId = String(item.id); el.removeAttribute('data-driver-suggestion-id'); }
            notificationList.prepend(el);
        }

        const visibleCount = Math.max(
            0,
            visibleNotificationCount - oldNotificationSuggestions.length + data.items.length,
        );
        if (visibleCount === 0) {
            const emptyMessage = document.createElement('p');
            emptyMessage.className = 'notification-empty';
            emptyMessage.textContent = 'Hiện không có thông báo cần xử lý.';
            notificationList.append(emptyMessage);
        }
        if (notificationSummary) {
            notificationSummary.textContent =
                `${visibleCount} mục hiển thị · ${totalCount} mục cần chú ý`;
        }

        const alertCard = document.querySelector('.alert-card');
        const cardHeading = alertCard?.querySelector('.card-heading');
        if (alertCard && cardHeading) {
            alertCard.querySelectorAll('[data-driver-suggestion-id],[data-admin-notification-id]').forEach((item) => item.remove());
            alertCard.querySelector('.empty')?.remove();
            for (const item of [...data.items].slice(0, 3).reverse()) {
                cardHeading.after(createSuggestionItem(item, true));
            }
            const cardAlerts = [...alertCard.querySelectorAll('.alert')];
            cardAlerts.slice(3).forEach((item) => item.remove());
            if (cardAlerts.length === 0 && data.items.length === 0) {
                const emptyMessage = document.createElement('p');
                emptyMessage.className = 'empty';
                emptyMessage.textContent = 'Hiện không có cảnh báo cần xử lý.';
                cardHeading.after(emptyMessage);
            }
        }

        try {
            window.sessionStorage.setItem(storageKey, String(totalCount));
        } catch (error) {
            console.warn('Could not persist dashboard notification count.', error);
        }

        if (totalCount > previousTotalCount) {
            ringBell();
        }
    };

    let refreshInProgress = false;
    const pollDriverSuggestions = async () => {
        if (refreshInProgress || document.hidden) {
            return;
        }
        refreshInProgress = true;
        try {
            await refreshDriverSuggestions();
        } catch (error) {
            console.error('Could not refresh driver suggestion notifications.', error);
        } finally {
            refreshInProgress = false;
        }
    };

    pollDriverSuggestions();
    window.setInterval(pollDriverSuggestions, 15000);
})();
