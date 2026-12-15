(() => {
    const widget = document.querySelector('.vehicle-chat-widget');
    if (!widget) return;

    const panel = widget.querySelector('.vehicle-chat-panel');
    const launcher = widget.querySelector('.vehicle-chat-launcher');
    const closeButton = widget.querySelector('.vehicle-chat-close');
    const messages = widget.querySelector('[data-chat-messages]');
    const form = widget.querySelector('[data-chat-form]');
    const input = form.querySelector('input[name="message"]');
    const sendButton = form.querySelector('button[type="submit"]');
    const csrfToken = form.querySelector('[name="csrfmiddlewaretoken"]').value;
    let pending = false;

    const scrollToLatest = () => {
        messages.scrollTop = messages.scrollHeight;
    };

    const addMessage = (text, role, vehicles = [], count = 0) => {
        const message = document.createElement('div');
        message.className = `vehicle-chat-message ${role}`;
        const paragraph = document.createElement('p');
        paragraph.textContent = text;
        message.append(paragraph);

        if (vehicles.length) {
            const results = document.createElement('div');
            results.className = 'vehicle-chat-results';
            vehicles.forEach((vehicle) => {
                if (!vehicle.url || !vehicle.url.startsWith('/vehicles/')) return;
                const link = document.createElement('a');
                link.href = vehicle.url;
                link.textContent = `${vehicle.plate_number} · ${vehicle.code}`;
                const details = document.createElement('small');
                const currentKm = Number(vehicle.current_km);
                details.textContent = `${vehicle.vehicle_type} \u00b7 ${vehicle.status} \u00b7 ${vehicle.unit} \u00b7 ${Number.isFinite(currentKm) ? currentKm.toLocaleString('vi-VN') : '-'} km`;
                const expiry = document.createElement('small');
                expiry.textContent = `\u0110\u0103ng ki\u1ec3m: ${vehicle.inspection_expiry || 'Ch\u01b0a ghi nh\u1eadn'} \u00b7 B\u1ea3o hi\u1ec3m: ${vehicle.insurance_expiry || 'Ch\u01b0a ghi nh\u1eadn'}`;
                link.append(details, expiry);
                results.append(link);
            });
            if (count > vehicles.length) {
                const more = document.createElement('small');
                more.textContent = `Còn ${count - vehicles.length} kết quả khác. Hãy tìm chính xác hơn.`;
                results.append(more);
            }
            if (results.childElementCount) message.append(results);
        }

        messages.append(message);
        scrollToLatest();
        return message;
    };

    const setOpen = (isOpen) => {
        panel.hidden = !isOpen;
        launcher.setAttribute('aria-expanded', String(isOpen));
        if (isOpen) input.focus();
    };

    launcher.addEventListener('click', () => setOpen(panel.hidden));
    closeButton.addEventListener('click', () => setOpen(false));

    widget.querySelectorAll('[data-chat-prompt]').forEach((button) => {
        button.addEventListener('click', () => {
            input.value = button.dataset.chatPrompt;
            form.requestSubmit();
        });
    });

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const question = input.value.trim();
        if (!question || pending) return;

        addMessage(question, 'user');
        input.value = '';
        pending = true;
        sendButton.disabled = true;
        form.setAttribute('aria-busy', 'true');
        const pendingMessage = addMessage('Đang tra cứu hồ sơ...', 'bot pending');

        try {
            const response = await fetch(widget.dataset.endpoint, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken,
                },
                body: JSON.stringify({ message: question }),
            });
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.error || 'Không thể tra cứu lúc này.');
            pendingMessage.remove();
            addMessage(payload.answer, 'bot', payload.vehicles, payload.count);
        } catch (error) {
            pendingMessage.remove();
            addMessage(
                error instanceof Error ? error.message : 'Không thể kết nối để tra cứu. Vui lòng thử lại.',
                'bot',
            );
        } finally {
            pending = false;
            sendButton.disabled = false;
            form.removeAttribute('aria-busy');
            input.focus();
        }
    });
})();
