import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'

function panel(startSession, path = 'C:\\parts\\bracket.stl', output = '') {
  let plugin
  let component
  let feedback
  let stateIndex = 0
  const states = [path, 'mm', output, null, 0]
  const translations = {}
  const React = {
    createElement: (type, props, ...children) => ({ type, props, children }),
    useState: () => {
      const index = stateIndex++
      return [states[index], value => { if (index === 3) feedback = value }]
    },
    useEffect: () => {},
    Fragment: 'fragment',
  }
  vm.runInNewContext(readFileSync(new URL('../client.js', import.meta.url), 'utf8'), {
    window: { __ModuleLoader__: { load: value => { plugin = value } } },
    console: { error: () => {} },
  })
  const ctx = {
    locale: {
      bind: () => key => translations[key],
      register: (_namespace, language, values) => {
        if (language === 'en') Object.assign(translations, values)
        return () => {}
      },
      subscribe: () => () => {},
    },
    effect: callback => callback(),
    get: () => ({ startSession }),
    slots: {
      inject: (_name, callback) => callback(),
      register: (slot, value) => { if (slot.name === 'main') component = value },
    },
  }
  plugin.factory(() => React).apply(ctx)
  const tree = component()
  function find(node, type) {
    if (!node || typeof node !== 'object') return undefined
    if (node.type === type) return node
    for (const child of node.children.flat(Infinity)) {
      const result = find(child, type)
      if (result) return result
    }
  }
  return {
    submit: () => find(tree, 'form').props.onSubmit({ preventDefault() {} }),
    feedback: () => feedback,
  }
}

test('paths and output names containing template tokens remain literal', async () => {
  let prompt
  const ui = panel((_workspace, options) => { prompt = options.prompt },
    'C:\\parts\\{unit}-{output}.stl', 'target-{path}.SLDPRT')
  await ui.submit()
  assert.ok(prompt.includes('C:\\parts\\{unit}-{output}.stl'))
  assert.ok(prompt.includes('target-{path}.SLDPRT'))
  assert.match(prompt, /more than 100 unique dimensions/)
  assert.match(prompt, /two-way deviation/)
  assert.match(prompt, /oblique cuts, intersecting fillets and two-section cubic lofts/)
  assert.match(prompt, /-FitEnvelope auto/)
  assert.match(prompt, /reopened exports/)
})

test('asynchronous session failure reports error instead of success', async () => {
  // Catch locally to avoid an unhandled rejection on the pre-fix implementation.
  const rejection = Promise.reject(new Error('workspace unavailable'))
  rejection.catch(() => {})
  const ui = panel(() => rejection)
  await ui.submit()
  assert.equal(ui.feedback().kind, 'error')
})

test('session success is reported only after asynchronous creation resolves', async () => {
  let resolve
  const pending = new Promise(done => { resolve = done })
  const ui = panel(() => pending)
  const submission = ui.submit()
  assert.equal(ui.feedback(), undefined)
  resolve()
  await submission
  assert.equal(ui.feedback().kind, 'success')
})

test('blank path does not create a session', async () => {
  let calls = 0
  const ui = panel(() => { calls++ }, '   ')
  await ui.submit()
  assert.equal(calls, 0)
  assert.equal(ui.feedback().kind, 'error')
})
