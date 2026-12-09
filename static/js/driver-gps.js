(() => {
    const panel = document.querySelector('[data-driver-gps]');
    if (!panel) return;

    const startButton = panel.querySelector('[data-driver-gps-start]');
    const stopButton = panel.querySelector('[data-driver-gps-stop]');
    const tripSelect = panel.querySelector('[data-driver-gps-trip]');
    const status = panel.querySelector('[data-driver-gps-status]');
    const endpoint = panel.dataset.updateUrl;
    const minimumInterval = 15000;
    let watchId = null;
    let sessionId = null;
    let sharing = false;
    let requestInFlight = false;
    let pendingPosition = null;
    let sendTimer = null;
    let lastSentAt = 0;

    function showStatus(message, kind = '') {
        status.textContent = message;
        status.className = `driver-gps-status${kind ? ` ${kind}` : ''}`;
    }

    function setControls(active) {
        startButton.hidden = active;
        stopButton.hidden = !active;
        if (tripSelect) tripSelect.disabled = active;
        startButton.disabled = active || !navigator.geolocation || !tripSelect || !tripSelect.value;
    }

    function readCsrfToken() {
        const cookie = document.cookie
            .split('; ')
            .find((value) => value.startsWith('driver_csrftoken='));
        return cookie ? decodeURIComponent(cookie.slice('driver_csrftoken='.length)) : '';
    }

    function makeSessionId() {
        if (window.crypto && window.crypto.randomUUID) {
            return window.crypto.randomUUID();
        }
        const values = new Uint8Array(16);
        window.crypto.getRandomValues(values);
        values[6] = (values[6] & 0x0f) | 0x40;
        values[8] = (values[8] & 0x3f) | 0x80;
        return Array.from(values, (value) => value.toString(16).padStart(2, '0')).join('')
            .replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, '$1-$2-$3-$4-$5');
    }

    async function sendRequest(payload, keepalive = false) {
        const csrfToken = readCsrfToken();
        if (!csrfToken) {
            throw new Error('Không tìm thấy mã bảo vệ CSRF. Hãy tải lại trang rồi thử lại.');
        }
        const response = await fetch(endpoint, {
            method: 'POST',
            credentials: 'same-origin',
            keepalive,
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken,
                Accept: 'application/json',
            },
            body: JSON.stringify(payload),
        });
        const result = await response.json();
        if (!response.ok) {
            const error = new Error(result.detail || `Không thể gửi vị trí GPS (${response.status}).`);
            error.status = response.status;
            throw error;
        }
        return result;
    }

    function clearWatch() {
        if (watchId !== null) {
            navigator.geolocation.clearWatch(watchId);
            watchId = null;
        }
        if (sendTimer !== null) {
            window.clearTimeout(sendTimer);
            sendTimer = null;
        }
        pendingPosition = null;
    }

    function stopLocally() {
        sharing = false;
        clearWatch();
        setControls(false);
    }

    function queuePosition(position) {
        pendingPosition = position;
        if (sendTimer !== null) return;
        const wait = Math.max(0, minimumInterval - (Date.now() - lastSentAt));
        sendTimer = window.setTimeout(() => {
            sendTimer = null;
            const latestPosition = pendingPosition;
            pendingPosition = null;
            if (latestPosition && sharing) {
                sendPosition(latestPosition);
            }
        }, wait);
    }

    async function sendPosition(position) {
        if (!sharing || requestInFlight) {
            pendingPosition = position;
            return;
        }

        requestInFlight = true;
        lastSentAt = Date.now();
        showStatus('Đang gửi vị trí GPS đến hệ thống quản trị…');
        const coordinates = position.coords;
        try {
            const result = await sendRequest({
                action: 'update',
                session_id: sessionId,
                trip_id: tripSelect ? tripSelect.value : panel.dataset.tripId,
                latitude: coordinates.latitude,
                longitude: coordinates.longitude,
                accuracy_m: coordinates.accuracy,
            });
            if (sharing) {
                const accuracy = Number.isFinite(coordinates.accuracy)
                    ? ` · sai số khoảng ±${Math.round(coordinates.accuracy)} m`
                    : '';
                showStatus(`Đang chia sẻ GPS · cập nhật ${new Date(result.recorded_at).toLocaleTimeString('vi-VN')}${accuracy}.`);
            }
        } catch (error) {
            console.error('Không thể gửi vị trí GPS:', error);
            showStatus(error.message, 'error');
            if (error.status === 409) {
                stopLocally();
            }
        } finally {
            requestInFlight = false;
            if (pendingPosition && sharing) {
                queuePosition(pendingPosition);
            }
        }
    }

    function startSharing() {
        if (!navigator.geolocation) {
            showStatus('Trình duyệt không hỗ trợ định vị GPS.', 'error');
            return;
        }
        if (!window.isSecureContext) {
            showStatus('GPS cần HTTPS hoặc localhost để trình duyệt cho phép định vị.', 'error');
            return;
        }
        if (!window.crypto || !window.crypto.getRandomValues) {
            showStatus('Trình duyệt không hỗ trợ mã phiên GPS an toàn.', 'error');
            return;
        }
        if (!tripSelect || !tripSelect.value) {
            showStatus('Không tìm thấy chuyến đang thực hiện để gắn vị trí GPS.', 'error');
            return;
        }

        sessionId = makeSessionId();
        sharing = true;
        lastSentAt = 0;
        setControls(true);
        showStatus('Đang yêu cầu quyền truy cập vị trí của thiết bị…');
        try {
            watchId = navigator.geolocation.watchPosition(
                queuePosition,
                (error) => {
                    const messages = {
                        1: 'Bạn chưa cấp quyền vị trí. Hãy cho phép định vị trong cài đặt trình duyệt rồi thử lại.',
                        2: 'Thiết bị chưa xác định được vị trí. Hãy kiểm tra GPS và thử lại.',
                        3: 'Thiết bị định vị quá lâu. Hãy kiểm tra GPS và kết nối mạng.',
                    };
                    const message = messages[error.code] || `Không thể lấy vị trí GPS: ${error.message}`;
                    showStatus(message, 'error');
                    if (error.code === 1) {
                        stopLocally();
                        sessionId = null;
                    }
                },
                { enableHighAccuracy: true, maximumAge: 10000, timeout: 20000 },
            );
        } catch (error) {
            stopLocally();
            sessionId = null;
            showStatus(`Không thể khởi động GPS: ${error.message}`, 'error');
        }
    }

    async function stopSharing() {
        const stoppedSessionId = sessionId;
        stopLocally();
        if (!stoppedSessionId) {
            showStatus('Đã dừng chia sẻ GPS trên thiết bị.');
            return;
        }
        try {
            await sendRequest({ action: 'stop', session_id: stoppedSessionId });
            showStatus('Đã dừng chia sẻ GPS; vị trí hiện tại đã được xóa khỏi bản đồ quản trị.');
        } catch (error) {
            console.error('Không thể xác nhận dừng chia sẻ GPS:', error);
            showStatus(`Đã dừng GPS trên thiết bị nhưng chưa xác nhận được với máy chủ: ${error.message}`, 'error');
        } finally {
            sessionId = null;
        }
    }

    startButton.addEventListener('click', startSharing);
    stopButton.addEventListener('click', stopSharing);

    window.addEventListener('pagehide', () => {
        if (!sharing || !sessionId) return;
        const stoppedSessionId = sessionId;
        stopLocally();
        sendRequest({ action: 'stop', session_id: stoppedSessionId }, true)
            .catch((error) => console.warn('Không thể gửi xác nhận dừng GPS khi rời trang:', error));
    });

    setControls(false);
})();
