// Fork addition: loads the fork's TypeScript modules (src/custom) in jest,
// with their relative imports, and a minimal stand-in for React hooks. See
// CUSTOM.md ("Fonctionnalités", tests).
//
// The project's jest has no TypeScript transform and no DOM: the modules are
// transpiled here with the project's own `typescript`, each loader keeps its
// own module cache (one features.ts state shared by every module it loads),
// and imports from outside src/custom are given by the test (`mocks`).

const fs = require('fs');
const path = require('path');
const ts = require('typescript');

const SRC = path.join(__dirname, '..', 'src');

const resolveFile = (base) => {
    for (const candidate of [base, `${base}.ts`, `${base}.tsx`, `${base}.js`, path.join(base, 'index.ts'), path.join(base, 'index.js')]) {
        if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate;
    }
    return null;
};

const createLoader = (mocks = {}) => {
    const cache = new Map();

    const load = (file) => {
        if (cache.has(file)) return cache.get(file).exports;
        const module = { exports: {} };
        cache.set(file, module);
        const source = fs.readFileSync(file, 'utf8');
        const { outputText } = ts.transpileModule(source, {
            fileName: file,
            compilerOptions: {
                module: ts.ModuleKind.CommonJS,
                target: ts.ScriptTarget.ES2019,
                esModuleInterop: true,
                jsx: ts.JsxEmit.React,
            },
        });
        new Function('exports', 'require', 'module', outputText)(module.exports, makeRequire(path.dirname(file)), module);
        return module.exports;
    };

    const makeRequire = (dir) => (spec) => {
        if (Object.prototype.hasOwnProperty.call(mocks, spec)) return mocks[spec];
        // CSS modules: each class name is its own key.
        if (spec.endsWith('.less')) return new Proxy({}, { get: (_target, key) => (key === '__esModule' ? false : String(key)) });
        if (spec.startsWith('.')) {
            const file = resolveFile(path.join(dir, spec));
            if (file === null) throw new Error(`forkTsLoader: ${spec} not found from ${dir}`);
            if (!file.startsWith(path.join(SRC, 'custom'))) throw new Error(`forkTsLoader: mock ${spec} (outside src/custom)`);
            return load(file);
        }
        if (spec.startsWith('stremio/custom/')) return load(resolveFile(path.join(SRC, spec.slice('stremio/'.length))));
        if (spec.startsWith('stremio/')) throw new Error(`forkTsLoader: mock ${spec}`);
        return require(spec);
    };

    return {
        load: (relative) => load(resolveFile(path.join(__dirname, '..', relative))),
    };
};

// A stand-in for React's hooks, enough to run one hook (or a function
// component) in node: render() calls it, then runs the effects whose
// dependencies changed; unmount() runs the cleanups. A state update is kept
// for the next render(), which the test calls itself.
const createReact = () => {
    let slots = [];
    let index = 0;
    let pending = [];

    const changed = (before, after) => !before || !after || before.length !== after.length ||
        before.some((value, i) => !Object.is(value, after[i]));

    const useEffect = (effect, deps) => {
        const slot = index++;
        const previous = slots[slot];
        if (previous && !changed(previous.deps, deps)) return;
        slots[slot] = { deps, cleanup: previous?.cleanup };
        pending.push(() => {
            slots[slot].cleanup?.();
            const cleanup = effect();
            slots[slot].cleanup = typeof cleanup === 'function' ? cleanup : undefined;
        });
    };

    const React = {
        useState: (initial) => {
            const slot = index++;
            if (!(slot in slots)) slots[slot] = { value: typeof initial === 'function' ? initial() : initial };
            const state = slots[slot];
            return [state.value, (next) => {
                state.value = typeof next === 'function' ? next(state.value) : next;
            }];
        },
        useRef: (initial) => {
            const slot = index++;
            if (!(slot in slots)) slots[slot] = { current: initial };
            return slots[slot];
        },
        useMemo: (factory, deps) => {
            const slot = index++;
            const previous = slots[slot];
            if (!previous || changed(previous.deps, deps)) slots[slot] = { value: factory(), deps };
            return slots[slot].value;
        },
        useCallback: (callback, deps) => React.useMemo(() => callback, deps),
        useEffect,
        useLayoutEffect: useEffect,
        useSyncExternalStore: (_subscribe, getSnapshot) => getSnapshot(),
        createElement: (type, props, ...children) => ({ type, props: { ...props, children } }),
        forwardRef: (render) => render,
        memo: (component) => component,
        Fragment: 'Fragment',
    };
    React.default = React;

    return {
        React,
        render: (hook) => {
            index = 0;
            pending = [];
            const result = hook();
            const effects = pending;
            pending = [];
            effects.forEach((run) => run());
            return result;
        },
        unmount: () => {
            slots.forEach((slot) => slot?.cleanup?.());
            slots = [];
        },
    };
};

module.exports = { createLoader, createReact };
