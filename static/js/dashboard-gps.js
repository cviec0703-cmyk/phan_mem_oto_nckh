(() => {
    const map = document.querySelector('[data-gps-map]');
    if (!map) return;

    const endpoint = map.dataset.endpoint;
    const markers = map.querySelector('[data-gps-markers]');
    const emptyState = map.querySelector('[data-gps-empty]');
    const emptyTitle = map.querySelector('[data-gps-empty-title]');
    const emptyDetail = map.querySelector('[data-gps-empty-detail]');
    const mapStatus = map.querySelector('[data-gps-map-status]');
    const vehicleList = document.querySelector('[data-gps-vehicle-list]');
    let loading = false;

    function formatTime(value) {
        return new Date(value).toLocaleTimeString('vi-VN', {
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
        });
    }

    function getMarkerPositions(positions) {
        const averageLatitude = positions.reduce((sum, item) => sum + item.latitude, 0) / positions.length;
        const longitudeScale = Math.cos(averageLatitude * Math.PI / 180);
        const points = positions.map((item) => ({
            ...item,
            xValue: item.longitude * longitudeScale,
        }));
        const minX = Math.min(...points.map((item) => item.xValue));
        const maxX = Math.max(...points.map((item) => item.xValue));
        const minLatitude = Math.min(...points.map((item) => item.latitude));
        const maxLatitude = Math.max(...points.map((item) => item.latitude));
        const xPadding = Math.max((maxX - minX) * 0.15, 0.001);
        const yPadding = Math.max((maxLatitude - minLatitude) * 0.15, 0.001);
        const xRange = maxX - minX + xPadding * 2;
        const yRange = maxLatitude - minLatitude + yPadding * 2;

        return points.map((item) => ({
            ...item,
            x: 8 + ((item.xValue - minX + xPadding) / xRange) * 84,
            y: 12 + ((maxLatitude - item.latitude + yPadding) / yRange) * 72,
        }));
    }

    function createMarker(position) {
        const marker = document.createElement('button');
        const statusLabel = position.status === 'online' ? 'GPS trực tuyến' : 'Mất tín hiệu GPS';
        const accuracy = position.accuracy_m === null
            ? ''
            : ` · Sai số ±${Math.round(position.accuracy_m)} m`;
        marker.type = 'button';
        marker.className = `gps-marker ${position.status}`;
        marker.style.left = `${position.x}%`;
        marker.style.top = `${position.y}%`;
        marker.title = `${position.vehicle} · ${position.driver} · ${statusLabel} · ${formatTime(position.recorded_at)}`;
        marker.setAttribute(
            'aria-label',
            `${position.vehicle}, tài xế ${position.driver}, ${statusLabel}, `
            + `${position.latitude.toFixed(6)}, ${position.longitude.toFixed(6)}`
            + `${accuracy}, cập nhật ${formatTime(position.recorded_at)}`,
        );

        const icon = document.createElement('span');
        icon.className = 'gps-marker-icon';
        icon.setAttribute('aria-hidden', 'true');
        icon.textContent = '●';
        const label = document.createElement('span');
        label.className = 'gps-marker-label';
        label.textContent = position.vehicle;
        marker.append(icon, label);
        return marker;
    }

    function createVehicleRow(position) {
        const row = document.createElement('article');
        row.className = `gps-vehicle-row ${position.status}`;

        const details = document.createElement('div');
        const vehicle = document.createElement('strong');
        vehicle.textContent = position.vehicle;
        const driver = document.createElement('small');
        driver.textContent = `${position.driver} · ${position.unit} · ${position.trip}`;
        const coordinates = document.createElement('small');
        const accuracy = position.accuracy_m === null
            ? ''
            : ` · Sai số ±${Math.round(position.accuracy_m)} m`;
        coordinates.textContent = (
            `${position.latitude.toFixed(6)}, ${position.longitude.toFixed(6)}`
            + `${accuracy} · ${formatTime(position.recorded_at)}`
        );
        details.append(vehicle, driver, coordinates);

        const status = document.createElement('span');
        status.className = 'gps-vehicle-status';
        status.textContent = position.status === 'online' ? 'Đang gửi' : 'Mất tín hiệu';
        row.append(details, status);
        return row;
    }

    function renderPositions(positions) {
        markers.replaceChildren();
        vehicleList.replaceChildren();
        emptyState.hidden = positions.length > 0;

        if (!positions.length) {
            emptyTitle.textContent = 'Chưa có dữ liệu GPS';
            emptyDetail.textContent = 'Vị trí sẽ hiển thị khi tài xế chủ động bật chia sẻ GPS.';
            mapStatus.textContent = 'Chưa có phương tiện kết nối';
            return;
        }

        const validPositions = positions.filter((item) => (
            Number.isFinite(item.latitude)
            && Number.isFinite(item.longitude)
            && item.latitude >= -90
            && item.latitude <= 90
            && item.longitude >= -180
            && item.longitude <= 180
            && typeof item.recorded_at === 'string'
        ));
        if (!validPositions.length) {
            throw new Error('Dữ liệu tọa độ GPS không hợp lệ.');
        }

        const plottedPositions = getMarkerPositions(validPositions);
        plottedPositions.forEach((position) => {
            markers.append(createMarker(position));
            vehicleList.append(createVehicleRow(position));
        });

        const onlineCount = plottedPositions.filter((item) => item.status === 'online').length;
        const staleCount = plottedPositions.length - onlineCount;
        mapStatus.textContent = staleCount
            ? `${plottedPositions.length} xe · ${onlineCount} đang gửi · ${staleCount} mất tín hiệu`
            : `${plottedPositions.length} xe đang gửi GPS`;
    }

    async function refreshPositions(allowHidden = false) {
        if (loading || (document.hidden && !allowHidden)) return;
        loading = true;
        try {
            const response = await fetch(endpoint, {
                headers: { Accept: 'application/json' },
                credentials: 'same-origin',
                cache: 'no-store',
            });
            const payload = await response.json();
            if (!response.ok) {
                throw new Error(payload.detail || `Lỗi tải GPS (${response.status}).`);
            }
            if (!Array.isArray(payload.positions)) {
                throw new Error('Dữ liệu GPS từ máy chủ không đúng định dạng.');
            }
            renderPositions(payload.positions);
        } catch (error) {
            console.error('Không thể tải vị trí GPS:', error);
            mapStatus.textContent = 'Không thể cập nhật GPS';
            if (!markers.childElementCount) {
                emptyState.hidden = false;
                emptyTitle.textContent = 'Không tải được dữ liệu GPS';
                emptyDetail.textContent = error.message;
            }
        } finally {
            loading = false;
        }
    }

    refreshPositions(true);
    window.setInterval(refreshPositions, 15000);
    document.addEventListener('visibilitychange', refreshPositions);
})();
