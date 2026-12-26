'use strict';
// Run only DSL fragments with isolated, synthetic dependencies.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const patcher = require('../../../build_tools/native_battleinfo_patch.cjs');
const read = name => require('../../../build_data/patches/production/' + name + '.json');
const carousel = read('carousel_bridge.eu1018').operations;
const crew = read('crew_tooltip_bridge.eu1018').operations;
const op = i => carousel[i - 1].replace;
const plain = x => JSON.parse(JSON.stringify(x));
let groups = 0;
function check(name, run) {
    run();
    groups++;
    console.log('EU1018 PASS ' + name);
}

check('Carousel revision, remount, listener ownership and unload', () => {
    const listeners = new Map();
    const window = {
        addEventListener(name, fn) { assert(!listeners.has(name)); listeners.set(name, fn); },
        removeEventListener(name, fn) { assert.equal(listeners.get(name), fn); listeners.delete(name); }
    };
    let actions = 0;
    const context = {window, dkObservable: {box: n => ({get: () => n, set: v => { n = v; }})},
        dkRunInAction: f => { actions++; f(); }};
    const mount = () => vm.runInNewContext(op(2).split('var[sr,nr]')[0] + 'dkCarouselRevision', {...context});
    const box = mount();
    assert.equal(mount(), box);
    assert.equal(listeners.size, 2);
    listeners.get('dk-carousel-config')();
    assert.equal(box.get(), 1);
    assert.equal(actions, 1);
    listeners.get('unload')();
    assert.equal(listeners.size, 0);
    assert.equal(window.__dkCarouselRevision, undefined);
});

check('Carousel native hook order, widths, grouping and switch off', () => {
    const native = require('../../../mod/res/gui/gameface/mods/driftkings/vehicle_carousel/carousel_native.js');
    const order = [];
    let active = true;
    const context = {
        window: {DKCarouselNative: {rowCount: () => 3, footprint: () => 91, groupColumns: native.groupColumns}},
        dkCarouselConfig: () => active, Ze: v => v, Wx: {}, Rx: 'empty', v: [1, 2, 3, 4], _: 3,
        Gt() { order.push('adaptive'); return {single: 50, double: 60}; },
        Br: {useMemo(fn, deps) { order.push('memo'); assert.equal(deps.length, 2); return fn(); }}
    };
    const run = () => plain(vm.runInNewContext(op(10) + op(9) + ';return a}const ' +
        op(12) + ';[cy({carouselRows:2}),b]', {...context}));
    assert.deepEqual(run(), [91, [[1, 2, 3], [4, 'empty', 'empty']]]);
    active = false;
    assert.deepEqual(run(), [60, [[1, 2], [3, 4]]]);
    assert.deepEqual(order, ['memo', 'adaptive', 'memo', 'adaptive']);
});

check('Carousel filters, action permissions and refreshed sort input', () => {
    const items = [2, 1];
    let active = true;
    const ctx = {dkCarouselConfig: () => active, a: ['bonus','rented','ordinary'], r: [],
        window: {DKCarouselNative: {filterAllowed: x => x !== 'bonus', actionAllowed: x => x !== 'buyTank',
            compare: (a, b) => b - a}}, Xr: 0, wh: {buyTank:'buyTank',restoreTank:'restore',buySlot:'slot'},
        cs: {primitive: f => f}, c: {getAll: () => items}};
    const run = () => plain(vm.runInNewContext(op(3) + 'return a-s}const ' + op(4) +
        ';return t.sort((a,b)=>Dr(null,null,a,b))});const ' + op(5) + ';const ' + op(19) +
        ');[d,Nh(1,0).right,p()]', {...ctx}));
    assert.deepEqual(run(), [['ordinary'],['restore','slot'],[2,1]]);
    active = false;
    items.push(3);
    assert.deepEqual(run(), [['bonus','ordinary'],['buyTank','restore','slot'],[1,2,3]]);
});

check('Carousel tooltip identity and revision dependencies', () => {
    const member = {id: 42};
    const ctx = {_: member, t: 42, dkCarouselRevision: {get: () => 8}, JS: {read: () => 5},
        Br: {useMemo(fn, deps) { assert.deepEqual(plain(deps), [member, 42, 8]); return fn(); }},
        window: {__dkCrewProgression: {getRow: id => ({lines: [String(id)], kinds: ['xp']})}}};
    assert.deepEqual(plain(vm.runInNewContext(op(24), ctx).dkCrewProgression.lines), ['42']);
    delete ctx.window.__dkCrewProgression;
    assert.equal(vm.runInNewContext(op(24), ctx).dkCrewProgression, undefined);
});

check('Crew parser preserves tankman and optional arrays, rejects wrong bindings', () => {
    assert.match(crew[0].replace, /Gt as dkOptional/);
    const object = spec => value => {
        assert(value && typeof value === 'object');
        for (const [k, validate] of Object.entries(spec)) validate(value[k]);
        return value;
    };
    const context = {ae: fn => fn, c: schema => text => schema(JSON.parse(text)), x: object,
        E: object({id: v => assert.equal(typeof v, 'number')}),
        dkOptional: fn => v => { if (v !== undefined) fn(v); },
        f: () => v => assert.equal(typeof v, 'string'), l: fn => v => { assert(Array.isArray(v)); v.forEach(fn); }};
    const parser = locals => vm.runInNewContext('const ' + crew[1].replace + ';ie', locals);
    const decode = parser(context);
    const tankman = {id: 2};
    for (const dkCrewProgression of [undefined, {lines: [], kinds: []}, {lines:['ready'],kinds:['ready']},
        {lines:['unknown'],kinds:['unavailable']}]) {
        const input = JSON.stringify({tankman, dkCrewProgression});
        assert.deepEqual(plain(decode(input)), JSON.parse(input));
    }
    for (const data of [{}, {tankman:{}}, {tankman,dkCrewProgression:{}},
        {tankman,dkCrewProgression:{lines:[1],kinds:[]}}, {tankman,dkCrewProgression:null}]) {
        assert.throws(() => decode(JSON.stringify(data)));
    }
    assert.throws(() => parser({...context, c: undefined}));
    assert.throws(() => parser({...context, f: () => v => assert.equal(typeof v,'number')})(
        JSON.stringify({tankman,dkCrewProgression:{lines:['xp'],kinds:[]}})));
});

function battleFixture() {
    const children = ['Arena', 'StartTime', 'Player', 'PlayerStatus', 'CommendationScore']
        .map(name => '(0,Xa.jsx)(Wa.' + name + ',{})');
    return 'import{Sn as X,Ut as q}from"../chunks/lib.js";import{r as e}from"../chunks/rolldown-runtime.js";' +
        'var Ea=e(X()),ka="BattleInfo_fixture",Xa=e(q()),Wa={};var Gf=()=> (0,Xa.jsxs)(Wa,{children:[' +
        children.join(',') + ']});';
}

const source = battleFixture();
const manifest = id => ({...read('battleinfo_native.eu' + id), source_sha256: patcher.sha(source),
    output_sha256: '2e7d24c3a8ba70b0b1682ad59aef84e5fcf866e5bcb4eba7e8739cda5f5327c1'});
check('BattleInfo exact EU variants, one reversible child and determinism', () => {
    for (const id of ['1011','1018']) {
        const patch = manifest(id);
        const result = patcher.transform(source, patch);
        assert.equal(result.output, patcher.transform(source, patch).output);
        assert.equal(result.output.split(result.child).length, 2);
        assert.equal(result.output.replace(result.inserted, '').replace(result.child, ''), source);
        assert(result.expression.indexOf('Wa.CommendationScore') < result.expression.indexOf('__dkBattleInfoZone'));
        assert.throws(() => patcher.transform(result.output, patch), /already applied/);
    }
});
check('BattleInfo identity, runtime and hash failures', () => {
    const good = manifest('1018');
    for (const change of [{client_build:'1019'}, {client_revision:'1'}, {game_version:'2.4.2.1'},
        {realm:'XX'}, {schema_version:2}, {runtime_normalization:'none'}, {resource:'other'},
        {parser_version:'0'}, {entrypoint:'other'}, {runtime_inputs:[]}, {source_sha256:'0'.repeat(64)},
        {output_sha256:'0'.repeat(64)}, {runtime_inputs:good.runtime_inputs.map(item=>({...item,sha256:'bad'}))}]) {
        assert.throws(() => patcher.transform(source, {...good, ...change}));
    }
});
check('BattleInfo malformed AST, duplicate anchor and incorrect React import', () => {
    const node = patcher.locate(source).node;
    assert.throws(() => patcher.locate(source + ';' + source.slice(node.start, node.end)), /anchor count: 2/);
    for (const bad of [source.replace('Wa.Arena','Wa.Other'), source.replace('Wa.Player','Other.Player'),
        source.replace('Sn as X','Ut as X'), source.replace('var Gf=', 'var Other=')]) {
        assert.throws(() => patcher.transform(bad, {...manifest('1018'),source_sha256:patcher.sha(bad)}),
            /anchor count|bindings|context/);
    }
});
console.log('EU1018 groups passed: ' + groups);
