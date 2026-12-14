(() => {
    const userId = document.querySelector('meta[name="driver-user-id"]')?.content;
    const status = document.querySelector('[data-driver-network-status]');
    const draftsPanel = document.querySelector('[data-driver-drafts]');
    const draftList = document.querySelector('[data-driver-draft-list]');
    const draftCount = document.querySelector('[data-driver-draft-count]');
    if (!userId || !status || !draftsPanel || !draftList) {
        return;
    }

    const draftsKey = `vehicle-driver-drafts:${userId}`;
    const pendingKey = `${draftsKey}:pending`;

    function showStatus(message, kind) {
        status.textContent = message;
        status.className = `driver-network-status ${kind}`;
    }

    function readDrafts() {
        try {
            const value = localStorage.getItem(draftsKey);
            if (!value) {
                return [];
            }
            const parsed = JSON.parse(value);
            if (!Array.isArray(parsed) || parsed.some((draft) => (
                !draft
                || typeof draft.formId !== 'string'
                || !Array.isArray(draft.fields)
                || draft.fields.some((field) => (
                    !Array.isArray(field)
                    || typeof field[0] !== 'string'
                    || typeof field[1] !== 'string'
                ))
            ))) {
                throw new Error('Dữ liệu nháp không đúng định dạng.');
            }
            return parsed;
        } catch (error) {
            showStatus(`Không thể đọc nháp đã lưu: ${error.message}`, 'error');
            return [];
        }
    }

    function saveDrafts(drafts) {
        try {
            localStorage.setItem(draftsKey, JSON.stringify(drafts));
            return true;
        } catch (error) {
            showStatus(`Không thể lưu nháp trên thiết bị: ${error.message}`, 'error');
            return false;
        }
    }

    function clearPendingDraft() {
        try {
            localStorage.removeItem(pendingKey);
        } catch (error) {
            showStatus(`Không thể cập nhật trạng thái nháp: ${error.message}`, 'error');
        }
    }

    function removeDraft(formId) {
        const drafts = readDrafts().filter((draft) => draft.formId !== formId);
        saveDrafts(drafts);
        renderDrafts();
    }

    function matchingForm(formId) {
        return Array.from(document.querySelectorAll('[data-driver-form-id]'))
            .find((form) => form.dataset.driverFormId === formId);
    }

    function restoreDraft(draft) {
        const form = matchingForm(draft.formId);
        if (!form) {
            showStatus('Biểu mẫu của nháp này không còn khả dụng. Hãy xóa nháp hoặc liên hệ điều phối.', 'offline');
            return;
        }
        for (const [name, value] of draft.fields) {
            const field = Array.from(form.elements).find((element) => element.name === name);
            if (field && field.type !== 'hidden' && field.name !== 'csrfmiddlewaretoken') {
                field.value = value;
            }
        }
        const details = form.closest('details');
        if (details) details.open = true;
        form.scrollIntoView({ behavior: 'smooth', block: 'center' });
        showStatus('Đã khôi phục nháp. Vui lòng kiểm tra thông tin rồi gửi khi có kết nối.', 'online');
    }

    function renderDrafts() {
        const drafts = readDrafts();
        if (draftCount) draftCount.textContent = String(drafts.length);
        draftList.replaceChildren();
        draftsPanel.hidden = drafts.length === 0;

        let pendingId = null;
        try {
            pendingId = localStorage.getItem(pendingKey);
        } catch (error) {
            pendingId = null;
        }

        for (const draft of drafts) {
            const item = document.createElement('li');
            item.className = 'driver-draft-item';
            const main = document.createElement('div');
            main.className = 'driver-draft-item-main';
            const title = document.createElement('span');
            title.className = 'driver-draft-item-title';
            title.textContent = draft.title || 'Nháp biểu mẫu';
            const meta = document.createElement('span');
            meta.className = 'driver-draft-item-meta';
            meta.textContent = new Date(draft.updatedAt).toLocaleString('vi-VN');
            const sending = pendingId === draft.formId;
            const state = document.createElement('span');
            state.className = `driver-draft-status${sending ? ' sending' : ' queued'}`;
            state.textContent = sending ? 'Đang gửi' : (navigator.onLine ? 'Chưa gửi' : 'Chờ gửi · ngoại tuyến');
            main.append(title, meta, state);

            const actions = document.createElement('div');
            actions.className = 'driver-draft-actions';
            const form = matchingForm(draft.formId);

            const send = document.createElement('button');
            send.type = 'button';
            send.textContent = 'Gửi';
            send.disabled = sending || !navigator.onLine || !form;
            send.addEventListener('click', () => {
                restoreDraft(draft);
                if (form && navigator.onLine) form.requestSubmit();
            });

            const restore = document.createElement('button');
            restore.type = 'button';
            restore.textContent = 'Mở biểu mẫu';
            restore.disabled = !form;
            restore.addEventListener('click', () => restoreDraft(draft));

            const discard = document.createElement('button');
            discard.type = 'button';
            discard.textContent = 'Xóa nháp';
            discard.addEventListener('click', () => removeDraft(draft.formId));

            actions.append(send, restore, discard);
            item.append(main, actions);
            draftList.append(item);
        }
    }

    function captureForm(form) {
        return {
            formId: form.dataset.driverFormId,
            title: form.dataset.draftTitle || 'Thông tin chuyến xe',
            fields: Array.from(new FormData(form).entries())
                .filter(([name, value]) => name !== 'csrfmiddlewaretoken' && typeof value === 'string'),
            updatedAt: new Date().toISOString(),
        };
    }

    function updateNetworkStatus() {
        if (status.classList.contains('error')) {
            return;
        }
        if (navigator.onLine) {
            if (status.classList.contains('offline')) {
                showStatus('Đã có kết nối mạng. Hãy khôi phục và gửi các nháp cần đồng bộ.', 'online');
            } else if (!status.textContent) {
                status.className = 'driver-network-status';
            }
        } else {
            showStatus('Đang ngoại tuyến. Biểu mẫu sẽ được lưu thành nháp trên thiết bị, chưa gửi lên hệ thống.', 'offline');
        }
    }

    let pendingFormId = null;
    try {
        pendingFormId = localStorage.getItem(pendingKey);
    } catch (error) {
        showStatus(`Không thể đọc trạng thái nháp: ${error.message}`, 'error');
    }
    const hasSuccessMessage = document.querySelector('[data-driver-message][data-message-level~="success"]');
    if (pendingFormId && hasSuccessMessage) {
        const drafts = readDrafts().filter((draft) => draft.formId !== pendingFormId);
        saveDrafts(drafts);
        clearPendingDraft();
    }

    document.querySelectorAll('form[data-offline-form]').forEach((form) => {
        form.addEventListener('submit', (event) => {
            const hasFiles = Array.from(form.querySelectorAll('input[type="file"]'))
                .some((input) => input.files && input.files.length > 0);

            if (!navigator.onLine) {
                event.preventDefault();
                if (hasFiles) {
                    showStatus('Biểu mẫu có ảnh cần tải lên; hãy kết nối mạng để gửi tệp.', 'offline');
                    return;
                }
                const draft = captureForm(form);
                const drafts = readDrafts().filter((item) => item.formId !== draft.formId);
                drafts.push(draft);

                if (saveDrafts(drafts)) {
                    try {
                        localStorage.setItem(pendingKey, draft.formId);
                    } catch (error) {
                        showStatus(`Không thể theo dõi trạng thái gửi nháp: ${error.message}`, 'error');
                    }
                    showStatus('Đã lưu nháp trên thiết bị. Nháp chưa được gửi lên hệ thống; hãy đồng bộ khi có mạng.', 'offline');
                    renderDrafts();
                }
                return;
            }

            if (hasFiles) {
                // Online: let the browser submit the real files; do not create an incomplete draft.
                return;
            }

            const draft = captureForm(form);
            const drafts = readDrafts().filter((item) => item.formId !== draft.formId);
            drafts.push(draft);

            if (saveDrafts(drafts)) {
                try {
                    localStorage.setItem(pendingKey, draft.formId);
                } catch (error) {
                    showStatus(`Không thể theo dõi trạng thái gửi nháp: ${error.message}`, 'error');
                }
            }
        });
    });

    document.querySelectorAll('form[data-requires-network]').forEach((form) => {
        form.addEventListener('submit', (event) => {
            if (!navigator.onLine) {
                event.preventDefault();
                showStatus('Cần có kết nối mạng để gửi báo cáo sự cố và ảnh lên quản lý kỹ thuật.', 'offline');
            }
        });
    });

    document.querySelectorAll('[data-driver-action]').forEach((button) => {
        button.addEventListener('click', () => {
            const action = button.dataset.driverAction;
            const card = button.closest('.driver-card');
            const selector = `[data-driver-panel="${action}"]`;
            const panel = card
                ? card.querySelector(selector)
                : document.querySelector(selector);
            if (!panel) {
                showStatus('Thao tác này cần một chuyến đang thực hiện được phân công cho bạn.', 'offline');
                return;
            }
            panel.open = true;
            panel.scrollIntoView({ block: 'center' });
        });
    });

    function pendingDraft() {
        let id = null;
        try {
            id = localStorage.getItem(pendingKey);
        } catch (error) {
            return null;
        }
        if (!id) {
            return null;
        }
        return readDrafts().find((draft) => draft.formId === id) || null;
    }

    function syncPendingDraft() {
        if (!navigator.onLine) {
            return;
        }
        const draft = pendingDraft();
        if (!draft) {
            return;
        }
        const form = matchingForm(draft.formId);
        if (!form) {
            clearPendingDraft();
            showStatus('Nháp này không còn khả dụng. Hãy xóa nháp hoặc liên hệ điều phối.', 'error');
            renderDrafts();
            return;
        }
        restoreDraft(draft);
        form.requestSubmit();
    }

    renderDrafts();
    updateNetworkStatus();
    syncPendingDraft();
    window.addEventListener('online', () => {
        updateNetworkStatus();
        renderDrafts();
        syncPendingDraft();
    });
    window.addEventListener('offline', () => {
        updateNetworkStatus();
        renderDrafts();
    });

    if ('serviceWorker' in navigator) {
        navigator.serviceWorker.register('/driver/service-worker.js', { scope: '/driver/' })
            .catch((error) => {
                showStatus(`Không thể cài đặt chế độ ứng dụng ngoại tuyến: ${error.message}`, 'offline');
            });
    }
})();
