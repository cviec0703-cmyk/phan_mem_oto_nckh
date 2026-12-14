(() => {
    const readCookie = (name) => {
        const entry = document.cookie.split('; ').find((row) => row.startsWith(`${name}=`));
        return entry ? decodeURIComponent(entry.slice(name.length + 1)) : '';
    };
    const readCsrfToken = () => {
        const formToken = document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (formToken && formToken.value) return formToken.value;
        return readCookie('driver_csrftoken');
    };

    const accountDialog = document.getElementById('driver-account-dialog');
    document.querySelectorAll('[data-driver-open-account]').forEach((button) => {
        button.addEventListener('click', () => {
            if (!accountDialog) return;
            if (typeof accountDialog.showModal === 'function') {
                if (!accountDialog.open) accountDialog.showModal();
            } else {
                accountDialog.setAttribute('open', '');
            }
        });
    });

    const notificationDialog = document.getElementById('driver-notifications-fullscreen');
    if (notificationDialog) {
        const list = notificationDialog.querySelector('[data-driver-notifications-list]');
        const status = notificationDialog.querySelector('[data-driver-notifications-status]');
        const feedUrl = notificationDialog.dataset.feedUrl;
        const readUrl = notificationDialog.dataset.readUrl;
        let refreshTimer = null;

        function setStatus(message) {
            if (!status) return;
            status.textContent = message || '';
            status.hidden = !message;
        }

        function updateBadges(unread) {
            const count = Number(unread) || 0;
            document.querySelectorAll('[data-driver-nav-badge]').forEach((badge) => {
                badge.textContent = String(count);
                badge.hidden = count === 0;
            });
            const headerBadge = document.getElementById('driver-notification-badge');
            if (headerBadge) {
                headerBadge.textContent = String(count);
                headerBadge.hidden = count === 0;
            }
        }

        function renderItems(data) {
            if (!list) return;
            list.replaceChildren();
            const items = Array.isArray(data.items) ? data.items : [];
            if (!items.length) {
                const empty = document.createElement('li');
                empty.className = 'driver-notification-empty';
                empty.textContent = 'Chưa có thông báo.';
                list.append(empty);
                return;
            }
            items.forEach((item) => {
                const row = document.createElement('li');
                row.className = 'driver-notification-item' + (item.is_read ? '' : ' unread');
                const top = document.createElement('div');
                top.className = 'driver-notification-item-top';
                const title = document.createElement('strong');
                title.textContent = item.title || 'Thông báo';
                const time = document.createElement('small');
                time.textContent = item.created_at || '';
                top.append(title, time);
                row.append(top);
                if (item.message) {
                    const message = document.createElement('p');
                    message.textContent = item.message;
                    row.append(message);
                }
                if (item.order_code) {
                    const order = document.createElement('small');
                    order.textContent = `Mã điều động: ${item.order_code}`;
                    row.append(order);
                }
                list.append(row);
            });
            updateBadges(data.unread);
        }

        async function load() {
            setStatus('');
            try {
                const response = await fetch(feedUrl, { headers: { Accept: 'application/json' } });
                const data = await response.json();
                if (!response.ok || !data.ok) {
                    throw new Error(data.error || 'Không thể tải thông báo.');
                }
                renderItems(data);
            } catch (error) {
                setStatus(`Không thể tải thông báo: ${error.message}`);
            }
        }

        async function markRead() {
            setStatus('Đang đánh dấu đã đọc...');
            try {
                const response = await fetch(readUrl, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': readCsrfToken(),
                        Accept: 'application/json',
                    },
                    body: '{}',
                });
                const data = await response.json();
                if (!response.ok || !data.ok) {
                    throw new Error(data.error || 'Không thể đánh dấu đã đọc.');
                }
                list.querySelectorAll('.driver-notification-item.unread').forEach((row) => {
                    row.classList.remove('unread');
                });
                updateBadges(0);
                setStatus('Đã đánh dấu tất cả thông báo là đã đọc.');
                await load();
                setStatus('Đã đánh dấu tất cả thông báo là đã đọc.');
            } catch (error) {
                setStatus(`Không thể đánh dấu đã đọc: ${error.message}`);
            }
        }

        function openDialog() {
            if (typeof notificationDialog.showModal === 'function') {
                if (!notificationDialog.open) notificationDialog.showModal();
            } else {
                notificationDialog.setAttribute('open', '');
            }
            load();
            if (refreshTimer) window.clearInterval(refreshTimer);
            refreshTimer = window.setInterval(load, 30000);
        }

        document.querySelectorAll('[data-driver-open-notifications-fullscreen]').forEach((button) => {
            button.addEventListener('click', openDialog);
        });
        notificationDialog.querySelector('[data-driver-notifications-close]')?.addEventListener('click', () => {
            if (typeof notificationDialog.close === 'function') notificationDialog.close();
            else notificationDialog.removeAttribute('open');
        });
        notificationDialog.querySelector('[data-driver-notifications-refresh]')?.addEventListener('click', load);
        notificationDialog.querySelector('[data-driver-notifications-mark-read]')?.addEventListener('click', markRead);
        notificationDialog.addEventListener('close', () => {
            if (refreshTimer) window.clearInterval(refreshTimer);
            refreshTimer = null;
        });
        notificationDialog.addEventListener('click', (event) => {
            if (event.target === notificationDialog) {
                if (typeof notificationDialog.close === 'function') notificationDialog.close();
                else notificationDialog.removeAttribute('open');
            }
        });
    }

    const offlineBanner = document.querySelector('[data-driver-offline-banner]');
    if (offlineBanner) {
        const offlineText = offlineBanner.querySelector('[data-driver-offline-text]');
        const retry = offlineBanner.querySelector('[data-driver-offline-retry]');
        const updateOffline = () => {
            const offline = !navigator.onLine;
            offlineBanner.hidden = !offline;
            document.body.classList.toggle('has-offline-banner', offline);
            if (offlineText && offline) {
                offlineText.textContent = 'Các nháp sẽ được lưu trên thiết bị và gửi khi có mạng.';
            }
        };
        retry?.addEventListener('click', () => {
            if (navigator.onLine) {
                window.location.reload();
                return;
            }
            if (offlineText) {
                offlineText.textContent = 'Vẫn đang ngoại tuyến. Kiểm tra mạng rồi thử lại.';
            }
        });
        window.addEventListener('online', () => {
            updateOffline();
            if (offlineText) offlineText.textContent = 'Các nháp sẽ được lưu trên thiết bị và gửi khi có mạng.';
        });
        window.addEventListener('offline', updateOffline);
        updateOffline();
    }

    const themeInputs = Array.from(document.querySelectorAll('[data-driver-theme]'));
    const textSizeInputs = Array.from(document.querySelectorAll('[data-driver-text-size]'));
    const media = window.matchMedia('(prefers-color-scheme: dark)');

    const readThemePreference = () => {
        try {
            return localStorage.getItem('vehicle-driver-theme') || 'system';
        } catch (error) {
            return 'system';
        }
    };
    const readTextSize = () => {
        try {
            return localStorage.getItem('vehicle-driver-text-size') || 'default';
        } catch (error) {
            return 'default';
        }
    };

    const applyTheme = (preference) => {
        const effective = preference === 'system' ? (media.matches ? 'dark' : 'light') : preference;
        document.documentElement.dataset.themePreference = preference;
        document.documentElement.dataset.theme = effective;
    };

    const applyTextSize = (size) => {
        document.documentElement.dataset.textSize = size;
    };

    const syncAppearanceControls = () => {
        const theme = readThemePreference();
        const textSize = readTextSize();
        themeInputs.forEach((input) => {
            input.checked = input.value === theme;
        });
        textSizeInputs.forEach((input) => {
            input.checked = input.value === textSize;
        });
    };

    themeInputs.forEach((input) => {
        input.addEventListener('change', () => {
            try {
                localStorage.setItem('vehicle-driver-theme', input.value);
            } catch (error) {
                return;
            }
            applyTheme(input.value);
        });
    });

    // Nút chuyển nhanh sáng/tối trên header
    const themeToggles = Array.from(document.querySelectorAll('[data-driver-theme-toggle]'));
    const toggleTheme = () => {
        const current = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
        const next = current === 'dark' ? 'light' : 'dark';
        try {
            localStorage.setItem('vehicle-driver-theme', next);
        } catch (error) {
            /* bỏ qua nếu không lưu được */
        }
        applyTheme(next);
        syncAppearanceControls();
        themeToggles.forEach((button) => {
            const isDark = next === 'dark';
            button.setAttribute('aria-pressed', String(isDark));
            button.setAttribute('aria-label', isDark ? 'Chuyển sang giao diện sáng' : 'Chuyển sang giao diện tối');
            button.setAttribute('title', isDark ? 'Chuyển sang giao diện sáng' : 'Chuyển sang giao diện tối');
        });
    };
    themeToggles.forEach((button) => {
        button.addEventListener('click', toggleTheme);
    });
    themeToggles.forEach((button) => {
        const isDark = document.documentElement.dataset.theme === 'dark';
        button.setAttribute('aria-pressed', String(isDark));
        button.setAttribute('aria-label', isDark ? 'Chuyển sang giao diện sáng' : 'Chuyển sang giao diện tối');
        button.setAttribute('title', isDark ? 'Chuyển sang giao diện sáng' : 'Chuyển sang giao diện tối');
    });

    textSizeInputs.forEach((input) => {
        input.addEventListener('change', () => {
            try {
                localStorage.setItem('vehicle-driver-text-size', input.value);
            } catch (error) {
                return;
            }
            applyTextSize(input.value);
        });
    });

    media.addEventListener('change', () => {
        if (readThemePreference() === 'system') applyTheme('system');
    });

    syncAppearanceControls();

    // Trên điện thoại, gập các khối phụ để trang chủ gọn hơn.
    const compactViewport = window.matchMedia('(max-width: 600px)');
    const folds = Array.from(document.querySelectorAll('[data-driver-fold]'));
    const expandButtons = Array.from(document.querySelectorAll('[data-driver-expand-list]'));
    let syncingFolds = false;

    const syncFolds = (media) => {
        if (!folds.length) return;
        syncingFolds = true;
        folds.forEach((fold) => {
            if (fold.dataset.userToggled === 'true') return;
            fold.open = !media.matches;
        });
        syncingFolds = false;
    };

    folds.forEach((fold) => {
        fold.addEventListener('toggle', () => {
            if (syncingFolds) return;
            fold.dataset.userToggled = 'true';
        });
    });

    if (compactViewport.addEventListener) {
        compactViewport.addEventListener('change', (event) => syncFolds(event));
    }
    syncFolds(compactViewport);

    // Mở form đề xuất khi bấm phím tắt "Gửi đề xuất" ở thao tác nhanh.
    document.querySelectorAll('[data-driver-open-suggestion]').forEach((link) => {
        link.addEventListener('click', () => {
            const fold = document.querySelector('#driver-suggestion [data-driver-fold]');
            if (fold) fold.open = true;
        });
    });

    // Chỉ hiển thị vài đề xuất gần nhất trên điện thoại, mở rộng khi cần.
    expandButtons.forEach((button) => {
        const container = button.closest('[data-driver-limited-list]');
        if (!container) return;
        const originalLabel = button.textContent;
        button.addEventListener('click', () => {
            const expanded = container.classList.toggle('is-expanded');
            button.textContent = expanded ? 'Thu gọn' : originalLabel;
        });
    });
})();