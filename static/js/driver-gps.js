(() => {
    const panel = document.querySelector('[data-driver-gps]');
    if (!panel) return;

    const startButton = panel.querySelector('[data-driver-gps-start]');
    const stopButton = panel.querySelector('[data-driver-gps-stop]');
    const tripSelect = panel.querySelector('[data-driver-gps-trip]');
    const status = panel.querySelector('[data-driver-gps-status]');
        const live = panel.querySelector('[data-driver-gps-live]');
        const liveState = panel.querySelector('[data-driver-gps-state]');
        const liveDetail = panel.querySelector('[data-driver-gps-detail]');
        const liveLat = panel.querySelector('[data-driver-gps-lat]');
        const liveLng = panel.querySelector('[data-driver-gps-lng]');
        const liveAccuracy = panel.querySelector('[data-driver-gps-accuracy]');
        const liveTime = panel.querySelector('[data-driver-gps-time]');
        const endpoint = panel.dataset.updateUrl;
        const minimumInterval = 15000;
        let watchId = null;
        let sessionId = null;
        let sharing = false;
        let requestInFlight = false;
        let pendingPosition = null;
        let sendTimer = null;
        let lastSentAt = 0;
        let lastPosition = null;

        function renderLive(state, detail, coords) {
            if (!live) return;
            live.classList.toggle('is-sharing', Boolean(coords && sharing));
            if (liveState) liveState.textContent = state;
            if (liveDetail) liveDetail.textContent = detail;
            if (coords) {
                lastPosition = coords;
                if (liveLat) liveLat.textContent = Number(coords.latitude).toFixed(6);
                if (liveLng) liveLng.textContent = Number(coords.longitude).toFixed(6);
                if (liveAccuracy) {
                    liveAccuracy.textContent = Number.isFinite(coords.accuracy)
                        ? `±${Math.round(coords.accuracy)} m`
                        : '—';
                }
                if (liveTime) liveTime.textContent = new Date().toLocaleTimeString('vi-VN');
            } else {
                if (liveLat) liveLat.textContent = '—';
                if (liveLng) liveLng.textContent = '—';
                if (liveAccuracy) liveAccuracy.textContent = '—';
                if (liveTime) liveTime.textContent = '—';
            }
        }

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
            const formToken = document.querySelector('input[name="csrfmiddlewaretoken"]');
            if (formToken && formToken.value) return formToken.value;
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
                            renderLive('Đang chia sẻ GPS', `Đã cập nhật ${new Date(result.recorded_at).toLocaleTimeString('vi-VN')}${accuracy}.`, coordinates);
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
                renderLive('Đang yêu cầu quyền', 'Đang truy cập vị trí thiết bị...', null);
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
                    renderLive('Đã dừng chia sẻ', 'Đã dừng trên thiết bị. Vị trí cuối được giữ để tham chiếu.', lastPosition);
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
                    renderLive('Đã dừng chia sẻ', 'Đã dừng chia sẻ GPS; vị trí hiện tại đã được xóa khỏi bản đồ quản trị.', lastPosition);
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
