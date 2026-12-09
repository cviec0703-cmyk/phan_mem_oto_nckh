(() => {
    const donut = document.querySelector('[data-vehicle-donut]');
    if (!donut) {
        return;
    }

    const tooltip = document.querySelector('[data-donut-tooltip]');
    const legendItems = Array.from(document.querySelectorAll('.donut-legend-item'));
    const chartType = donut.closest('.chart-type');
    if (tooltip && chartType) {
        chartType.append(tooltip);
    }

    legendItems.forEach((item) => {
        item.tabIndex = 0;
    });

    function showTooltip(text) {
        if (!tooltip) {
            return;
        }
        tooltip.textContent = text;
        tooltip.classList.add('is-visible');
        tooltip.setAttribute('aria-hidden', 'false');
    }

    function hideTooltip() {
        if (!tooltip) {
            return;
        }
        tooltip.classList.remove('is-visible');
        tooltip.setAttribute('aria-hidden', 'true');
    }

    function itemText(item) {
        return `${item.dataset.donutLabel}: ${item.dataset.donutCount} xe · ${item.dataset.donutPercent}% tổng số xe`;
    }

    donut.addEventListener('mousemove', (event) => {
        const rect = donut.getBoundingClientRect();
        const x = event.clientX - (rect.left + rect.width / 2);
        const y = event.clientY - (rect.top + rect.height / 2);
        const distance = Math.sqrt(x * x + y * y);
        const outerRadius = rect.width / 2;
        const innerRadius = outerRadius - 28;
        if (distance > outerRadius || distance < innerRadius) {
            hideTooltip();
            return;
        }
        let angle = Math.atan2(y, x) * 180 / Math.PI + 90;
        if (angle < 0) {
            angle += 360;
        }
        const percent = angle / 360 * 100;
        const item = legendItems.find((candidate) => {
            const start = Number(candidate.dataset.donutStart.replace(',', '.'));
            const end = Number(candidate.dataset.donutEnd.replace(',', '.'));
            return percent >= start && percent <= end;
        });
        if (item) {
            showTooltip(itemText(item));
        } else {
            hideTooltip();
        }
    });

    donut.addEventListener('mouseleave', hideTooltip);

    legendItems.forEach((item) => {
        item.addEventListener('mouseenter', () => showTooltip(itemText(item)));
        item.addEventListener('mouseleave', hideTooltip);
        item.addEventListener('focus', () => showTooltip(itemText(item)));
        item.addEventListener('blur', hideTooltip);
    });
})();
