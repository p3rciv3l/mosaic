// Run in the existing Chrome page. Use only the visible link for this report.
(link, [limit, timeout]) => {
    if (!link.matches('a[href][target="_blank" i]:not([download])') ||
        link.protocol !== 'https:' || link.origin !== location.origin ||
        link.username || link.password || link.href === location.href) return null;

    const controller = new AbortController();
    const abort = () => controller.abort();
    const timer = setTimeout(abort, timeout);
    async function read() {
        const response = await fetch(link.href, {
            mode: 'same-origin', credentials: 'same-origin', redirect: 'error',
            referrerPolicy: 'no-referrer', cache: 'no-store', signal: controller.signal
        });
        if (response.status !== 200 || Number(response.headers.get('content-length')) > limit)
            return '';
        const reader = response.body.getReader();
        const chunks = [];
        let size = 0;
        for (;;) {
            const {value, done} = await reader.read();
            if (done) break;
            size += value.length;
            if (size > limit) return '';
            chunks.push(value);
        }
        const file = new FileReader();
        return new Promise((resolve, reject) => {
            file.onload = () => resolve(file.result.split(',')[1]);
            file.onerror = reject;
            file.readAsDataURL(new Blob(chunks));
        });
    }
    const result = read().catch(() => '').finally(() => clearTimeout(timer));
    // Wake Python for cancellation even when the response has stalled.
    return {abort, wait: () => Promise.race([
        result, new Promise(resolve => setTimeout(() => resolve(null), 100))
    ])};
}
