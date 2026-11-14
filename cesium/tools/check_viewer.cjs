// Logic regression with a small Cesium test double. Actual WebGL/network needs a browser check.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '../output/viewer.html'), 'utf8');
const script = html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];
const flush = () => new Promise(resolve => setImmediate(resolve));

function event() {
    return {listeners: [], addEventListener(fn) {this.listeners.push(fn);}};
}
function harness(responses) {
    const layers = [], timers = [], urls = [], flights = [], status = {dataset: {}}, legend = {hidden: true};
    let serial = 0, created = 0;
    class Provider {
        constructor(options) {this.options = options; this.errorEvent = event(); created++;}
    }
    const imagery = {
        addImageryProvider(provider) {const layer = {provider}; layers.push(layer); return layer;},
        remove(layer) {const index = layers.indexOf(layer); assert.ok(index >= 0); layers.splice(index, 1);}
    };
    const Cesium = {
        Viewer: function () {this.imageryLayers = imagery; this.camera = {flyTo(options) {flights.push(options.destination);}};},
        EllipsoidTerrainProvider: function () {},
        OpenStreetMapImageryProvider: function () {this.errorEvent = event();},
        SingleTileImageryProvider: Provider,
        Rectangle: {fromDegrees(...values) {return values;}}
    };
    const context = {
        Cesium, window: {Cesium, OVERLAY_CONFIG: {}},
        document: {getElementById(id) {return id === 'legend' ? legend : status;}},
        location: {protocol: 'http:', search: '?live=1'}, URLSearchParams, AbortController, console,
        setTimeout(fn, delay) {const entry = {id: ++serial, fn, delay}; timers.push(entry); return entry.id;},
        clearTimeout(id) {const i = timers.findIndex(timer => timer.id === id); if (i >= 0) timers.splice(i, 1);},
        fetch(url) {urls.push(url); const body = responses.shift(); assert.ok(body, 'unexpected poll');
            return Promise.resolve({ok: true, json() {return Promise.resolve(body);}});}
    };
    vm.runInNewContext(script, context);
    return {layers, timers, urls, flights, status, legend, get created() {return created;},
        runTimer(delay) {const index = timers.findLastIndex(timer => timer.delay === delay);
            assert.ok(index >= 0, 'missing timer ' + delay); timers.splice(index, 1)[0].fn();}};
}
function item(index, rev = 0, seq = index) {
    return {id: 'photo' + index, rev, seq, png: '/photo' + index + '_r' + rev + '.png',
        rect: [120+index*.001, 30, 120.01+index*.001, 30.01], tile_size: [400, 300]};
}

(async function () {
    const all = Array.from({length: 100}, (_, index) => item(index + 1));
    const test = harness([
        {session: 'a', server_seq: 100, items: all},
        {session: 'a', server_seq: 101, items: [item(100, 7, 101)]},
        {session: 'a', server_seq: 101, items: [item(100, 7, 101)]},
        {session: 'b', server_seq: 1, items: []},
        {session: 'b', server_seq: 1, items: [item(1)]}
    ]);
    await flush();
    assert.equal(test.layers.length, 61, '100 records are capped at 60 plus the base layer');
    assert.equal(test.flights.length, 1);
    assert.ok(Math.abs(test.flights[0][0] - 120.041) < 1e-9, 'frame only retained layers after a full refresh');
    assert.ok(Math.abs(test.flights[0][2] - 120.11) < 1e-9, 'frame the entire retained footprint');
    test.runTimer(1000); await flush();
    assert.equal(test.layers.length, 61);
    assert.equal(test.created, 101);
    assert.equal(test.flights.length, 1, 'follow=false does not move camera on later revisions');
    assert.equal(test.layers.at(-1).provider.options.url, '/photo100_r7.png');
    test.runTimer(1000); await flush();
    assert.equal(test.created, 101, 'duplicate revisions do not create layers');
    test.runTimer(1000); await flush();
    assert.equal(test.layers.length, 1, 'session changes clear overlays');
    test.runTimer(1000); await flush();
    assert.equal(test.urls.at(-1), '/api/overlays?since=0');
    assert.equal(test.layers.length, 2);
    for (let retry = 1; retry <= 3; retry++) {
        test.layers.at(-1).provider.errorEvent.listeners[0]();
        test.runTimer(500 * retry);
        assert.ok(test.layers.at(-1).provider.options.url.includes('?t='));
        assert.equal(test.layers.length, 2);
    }
    test.layers.at(-1).provider.errorEvent.listeners[0]();
    assert.ok(test.status.textContent.includes('已重试 3 次'));
    const refresh = harness([{session: 'a', server_seq: 100, items: all}]);
    await flush();
    assert.equal(refresh.layers.length, 61);
    assert.equal(refresh.urls[0], '/api/overlays?since=0');
    const waiting = {id: 'photo1', rev: 0, seq: 1, status: 'waiting_scale', ground_alt_enu: null};
    const aligned = {...item(1, 7, 2), status: 'pair_aligned_ref', ground_alt_enu: 13.25,
        agl_m: 126.15, seam: {median_m: 0.75, p90_m: 1.25}};
    const geometry = harness([
        {session: 'geometry', server_seq: 1, items: [waiting]},
        {session: 'geometry', server_seq: 2, items: [aligned]},
        {session: 'geometry', server_seq: 2, items: []},
        {session: 'geometry', server_seq: 2, items: [item(1, 2, 1)]},
        {session: 'empty', server_seq: 0, items: []},
        {session: 'empty', server_seq: 0, items: []}
    ]);
    await flush();
    assert.equal(geometry.layers.length, 1, 'waiting records never create a provider or require a rect');
    assert.equal(geometry.created, 0);
    assert.equal(geometry.flights.length, 0);
    assert.equal(geometry.legend.hidden, false);
    assert.equal(geometry.status.dataset.state, 'waiting_scale');
    assert.ok(geometry.status.textContent.includes('等待尺度'));
    assert.ok(geometry.status.textContent.includes('地面高程（ENU）未知'), 'null height is not zero');
    geometry.runTimer(1000); await flush();
    assert.equal(geometry.urls.at(-1), '/api/overlays?since=1', 'waiting records still advance the cursor');
    assert.equal(geometry.layers.length, 2);
    assert.equal(geometry.layers.at(-1).provider.options.url, '/photo1_r7.png');
    assert.equal(geometry.flights.length, 1, 'first usable revision frames the camera');
    assert.equal(geometry.status.dataset.state, 'pair_aligned_ref');
    assert.ok(geometry.status.textContent.includes('地面高程（ENU）13.25 m'));
    assert.ok(geometry.status.textContent.includes('航高 126.15 m'));
    assert.ok(geometry.status.textContent.includes('接缝中位数 / P90 0.75 m / 1.25 m'));
    const displayed = geometry.status.textContent;
    geometry.runTimer(1000); await flush();
    assert.equal(geometry.status.textContent, displayed, 'empty polls retain the latest geometry metrics');
    geometry.runTimer(1000); await flush();
    assert.equal(geometry.created, 1, 'an older revision cannot replace a reprojected tile');
    assert.equal(geometry.status.textContent, displayed, 'older records do not replace latest metrics');
    geometry.runTimer(1000); await flush();
    geometry.runTimer(1000); await flush();
    assert.equal(geometry.layers.length, 1);
    assert.equal(geometry.status.dataset.state, '');
    assert.ok(!geometry.status.textContent.includes('126.15'), 'session reset clears geometry metrics');
    const adjusted = index => ({...item(index, index + 1, index + 10), status: 'ba_window',
        ground_alt_enu: 12 + index / 10, agl_m: 126,
        ba: {ok: true, rms_px: 1.25, gps_shift_m: 2.75}, timing_ms: {ba: 95.25},
        seam: {median_m: .3, p90_m: .6}});
    const bundle = harness([
        {session: 'bundle', server_seq: 2, items: [item(1), item(2)]},
        {session: 'bundle', server_seq: 13, items: [adjusted(1), adjusted(2), adjusted(3)]},
        {session: 'bundle', server_seq: 13, items: [item(1), item(2)]}
    ]);
    await flush();
    const oldLayers = bundle.layers.slice(1);
    bundle.runTimer(1000); await flush();
    assert.equal(bundle.layers.length, 4, 'one BA batch replaces two old tiles and adds one new tile');
    assert.equal(bundle.created, 5);
    assert.ok(oldLayers.every(layer => !bundle.layers.includes(layer)), 'both old revisions are removed');
    assert.deepEqual(bundle.layers.slice(1).map(layer => layer.provider.options.url),
        ['/photo1_r2.png', '/photo2_r3.png', '/photo3_r4.png']);
    assert.equal(bundle.status.dataset.state, 'ba_window');
    assert.ok(bundle.status.textContent.includes('窗口光束平差'));
    assert.ok(bundle.status.textContent.includes('重投影 RMS 1.25 px'));
    assert.ok(bundle.status.textContent.includes('GPS 修正 2.75 m'));
    assert.ok(bundle.status.textContent.includes('平差耗时 95.3 ms'));
    bundle.runTimer(1000); await flush();
    assert.equal(bundle.created, 5, 'old pair records cannot replace a batch of BA revisions');
    assert.ok(html.includes('<span data-state="ba_window">窗口光束平差</span>'));
    console.log('PASS: 100 overlays, cap, revisions, duplicate suppression, session reset, refresh, 3 retries, waiting scale, rev 7, geometry metrics, BA batch replacement and metrics');
})().catch(error => {console.error(error); process.exitCode = 1;});
