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
    const layers = [], timers = [], urls = [], flights = [], status = {dataset: {}};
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
        Cesium, window: {Cesium, OVERLAY_CONFIG: {}}, document: {getElementById() {return status;}},
        location: {protocol: 'http:', search: '?live=1'}, URLSearchParams, AbortController, console,
        setTimeout(fn, delay) {const entry = {id: ++serial, fn, delay}; timers.push(entry); return entry.id;},
        clearTimeout(id) {const i = timers.findIndex(timer => timer.id === id); if (i >= 0) timers.splice(i, 1);},
        fetch(url) {urls.push(url); const body = responses.shift(); assert.ok(body, 'unexpected poll');
            return Promise.resolve({ok: true, json() {return Promise.resolve(body);}});}
    };
    vm.runInNewContext(script, context);
    return {layers, timers, urls, flights, status, get created() {return created;},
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
        {session: 'a', server_seq: 101, items: [item(100, 1, 101)]},
        {session: 'a', server_seq: 101, items: [item(100, 1, 101)]},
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
    assert.equal(test.layers.at(-1).provider.options.url, '/photo100_r1.png');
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
    console.log('PASS: 100 overlays, cap, revisions, duplicate suppression, session reset, refresh, 3 retries');
})().catch(error => {console.error(error); process.exitCode = 1;});
