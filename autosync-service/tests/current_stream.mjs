// Print the stream playing in the Stremio desktop shell, read through the
// WebView debug port. Test tool only: the shell must have been started with
// WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9223
//
// node tests/current_stream.mjs [port]
// Prints JSON: { title, url, streamingUrl, name, behaviorHints }

const port = process.argv[2] || '9223';
const targets = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
const page = targets.find((target) => target.type === 'page');
if (!page) {
    console.error('No page on the debug port.');
    process.exit(1);
}

const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = reject;
});
const result = await new Promise((resolve) => {
    ws.onmessage = (message) => {
        const data = JSON.parse(message.data);
        if (data.id === 1) resolve(data.result?.result?.value);
    };
    const expression = `(async () => {
        const player = await window.core.getState('player');
        const stream = player.selected && player.selected.stream;
        if (!stream) return null;
        const meta = player.metaItem && player.metaItem.content;
        return {
            title: (meta && meta.name) || null,
            videoId: player.selected.streamRequest ? player.selected.streamRequest.path.id : null,
            url: stream.url || null,
            streamingUrl: stream.deepLinks && stream.deepLinks.externalPlayer
                ? stream.deepLinks.externalPlayer.streaming : null,
            name: stream.name || null,
            description: stream.description || null,
            behaviorHints: stream.behaviorHints || null,
        };
    })()`;
    ws.send(JSON.stringify({ id: 1, method: 'Runtime.evaluate', params: { expression, awaitPromise: true, returnByValue: true } }));
});
ws.close();
if (!result) {
    console.error('No stream selected in the player.');
    process.exit(1);
}
console.log(JSON.stringify(result, null, 2));
