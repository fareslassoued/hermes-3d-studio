import test from 'node:test'
import assert from 'node:assert/strict'

import {
  PRINTER_PROFILES,
  normalizePrinterModel,
  getPrinterProfile,
  computeBedCenter,
  evaluateBedFit,
  cameraPresetPose,
  computeMeasurement,
  sectionPlaneBounds,
  sectionPlaneEquation,
  formatSlicePrintBlock,
  isHexColor,
  normalizeHexColor,
  normalizeParamOptions,
  filterNotesForAsk,
  formatAskHermesBlock,
  presetValuesDiff,
  formatDiagnostics,
  suggestImportDesignName,
  createRenderCoalescer
} from '../dashboard/static/viewer-tools.js'

const bbox = (min, max) => ({
  min,
  max,
  size: [max[0] - min[0], max[1] - min[1], max[2] - min[2]]
})

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

test('PRINTER_PROFILES exposes the locked profiles', () => {
  assert.deepEqual(Object.keys(PRINTER_PROFILES), ['a1-mini', 'a1-p1s-x1c', 'h2d', 'off'])
  assert.deepEqual(PRINTER_PROFILES['a1-mini'], {
    id: 'a1-mini',
    label: 'A1 mini',
    shortLabel: 'A1 mini (180)',
    size: [180, 180, 180]
  })
  assert.deepEqual(PRINTER_PROFILES['a1-p1s-x1c'], {
    id: 'a1-p1s-x1c',
    label: 'A1 / P1S / X1C',
    shortLabel: 'A1/P1S/X1C (256)',
    size: [256, 256, 256]
  })
  assert.deepEqual(PRINTER_PROFILES.h2d, {
    id: 'h2d',
    label: 'H2D',
    shortLabel: 'H2D (350×320)',
    size: [350, 320, 325]
  })
  assert.deepEqual(PRINTER_PROFILES.off, {
    id: 'off',
    label: 'Off',
    shortLabel: 'Off',
    size: null
  })
})

test('normalizePrinterModel maps aliases and defaults unknowns', () => {
  assert.equal(normalizePrinterModel('a1-mini'), 'a1-mini')
  assert.equal(normalizePrinterModel('a1_mini'), 'a1-mini')
  assert.equal(normalizePrinterModel('a1mini'), 'a1-mini')
  assert.equal(normalizePrinterModel('mini'), 'a1-mini')
  assert.equal(normalizePrinterModel('A1 Mini'), 'a1-mini')
  assert.equal(normalizePrinterModel('h2d'), 'h2d')
  assert.equal(normalizePrinterModel('H2-D'), 'h2d')
  assert.equal(normalizePrinterModel('off'), 'off')
  assert.equal(normalizePrinterModel('none'), 'off')
  assert.equal(normalizePrinterModel('a1'), 'a1-p1s-x1c')
  assert.equal(normalizePrinterModel('p1s'), 'a1-p1s-x1c')
  assert.equal(normalizePrinterModel('p1p'), 'a1-p1s-x1c')
  assert.equal(normalizePrinterModel('x1c'), 'a1-p1s-x1c')
  assert.equal(normalizePrinterModel('x1e'), 'a1-p1s-x1c')
  assert.equal(normalizePrinterModel(''), 'a1-p1s-x1c')
  assert.equal(normalizePrinterModel('unknown'), 'a1-p1s-x1c')
  assert.equal(normalizePrinterModel(null), 'a1-p1s-x1c')
  assert.equal(normalizePrinterModel(undefined), 'a1-p1s-x1c')
  assert.equal(normalizePrinterModel(42), 'a1-p1s-x1c')
})

test('getPrinterProfile returns matching profile or fallback', () => {
  assert.equal(getPrinterProfile('a1-mini'), PRINTER_PROFILES['a1-mini'])
  assert.equal(getPrinterProfile('h2d'), PRINTER_PROFILES.h2d)
  assert.equal(getPrinterProfile('off'), PRINTER_PROFILES.off)
  assert.equal(getPrinterProfile('nope'), PRINTER_PROFILES['a1-p1s-x1c'])
  assert.equal(getPrinterProfile(null), PRINTER_PROFILES['a1-p1s-x1c'])
  assert.equal(getPrinterProfile('toString'), PRINTER_PROFILES['a1-p1s-x1c'])
})

test('computeBedCenter keeps centered models at origin', () => {
  const model = bbox([-50, -40, 0], [50, 40, 20])
  assert.deepEqual(computeBedCenter(model, PRINTER_PROFILES['a1-p1s-x1c']), [0, 0])
})

test('computeBedCenter centers offset models that fit the bed', () => {
  const model = bbox([100, 100, 0], [140, 150, 20])
  assert.deepEqual(computeBedCenter(model, PRINTER_PROFILES['a1-p1s-x1c']), [120, 125])
})

test('computeBedCenter returns origin for oversized or missing inputs', () => {
  const oversized = bbox([10, 10, 0], [310, 310, 20])
  assert.deepEqual(computeBedCenter(oversized, PRINTER_PROFILES['a1-p1s-x1c']), [0, 0])
  assert.deepEqual(computeBedCenter(bbox([0, 0, 0], [10, 10, 10]), PRINTER_PROFILES.off), [0, 0])
  assert.deepEqual(computeBedCenter(null, PRINTER_PROFILES['a1-p1s-x1c']), [0, 0])
  assert.deepEqual(computeBedCenter(bbox([0, 0, 0], [10, 10, 10]), null), [0, 0])
  // A profile id string is accepted as well.
  assert.deepEqual(computeBedCenter(bbox([100, 100, 0], [140, 150, 20]), 'a1-p1s-x1c'), [120, 125])
})

test('evaluateBedFit reports fits and summary on a clean centered model', () => {
  const model = bbox([-50, -40, 0], [50, 40, 20])
  const fit = evaluateBedFit(model, PRINTER_PROFILES['a1-p1s-x1c'])
  assert.equal(fit.active, true)
  assert.equal(fit.profile.id, 'a1-p1s-x1c')
  assert.equal(fit.fits, true)
  assert.deepEqual(fit.overflowAxes, [])
  assert.equal(fit.belowBed, false)
  assert.deepEqual(fit.bedCenter, [0, 0])
  assert.equal(fit.summary, 'Fits A1/P1S/X1C (256)')
})

test('evaluateBedFit accepts profile ids and detects overflow axes', () => {
  const model = bbox([0, 0, -1], [300, 260, 250])
  const fit = evaluateBedFit(model, 'a1-p1s-x1c')
  assert.equal(fit.active, true)
  assert.equal(fit.fits, false)
  assert.deepEqual(fit.overflowAxes, [
    { axis: 'X', modelMm: 300, bedMm: 256 },
    { axis: 'Y', modelMm: 260, bedMm: 256 }
  ])
  assert.equal(fit.belowBed, true)
  assert.match(fit.summary, /^Overflow:/)
  assert.match(fit.summary, /X 300 > 256 mm/)
  assert.match(fit.summary, /Y 260 > 256 mm/)
  assert.deepEqual(fit.bedCenter, [0, 0])
})

test('evaluateBedFit detects Z overflow and the below-bed threshold', () => {
  const fitsZ = bbox([0, 0, -0.05], [10, 10, 10])
  assert.equal(evaluateBedFit(fitsZ, 'a1-p1s-x1c').belowBed, false)
  const below = bbox([0, 0, -0.051], [10, 10, 10])
  assert.equal(evaluateBedFit(below, 'a1-p1s-x1c').belowBed, true)
  const tall = bbox([0, 0, 0], [10, 10, 300])
  const fit = evaluateBedFit(tall, 'a1-p1s-x1c')
  assert.equal(fit.fits, false)
  assert.deepEqual(fit.overflowAxes, [{ axis: 'Z', modelMm: 300, bedMm: 256 }])
})

test('evaluateBedFit handles off profile and missing bbox', () => {
  const model = bbox([0, 0, 0], [500, 500, 500])
  const off = evaluateBedFit(model, 'off')
  assert.equal(off.active, false)
  assert.equal(off.fits, true)
  assert.deepEqual(off.overflowAxes, [])
  assert.equal(off.belowBed, false)
  assert.deepEqual(off.bedCenter, [0, 0])
  assert.equal(off.summary, 'Build plate off')

  const noBbox = evaluateBedFit(null, 'a1-mini')
  assert.equal(noBbox.active, true)
  assert.equal(noBbox.fits, true)
  assert.equal(noBbox.profile.id, 'a1-mini')
})

test('cameraPresetPose returns Z-up poses for all presets', () => {
  const model = bbox([-10, -10, 0], [10, 10, 20])
  const iso = cameraPresetPose(model, 'iso')
  assert.deepEqual(iso.target, [0, 0, 10])
  assert.ok(iso.position[0] > 0)
  assert.ok(iso.position[1] < 0)
  assert.ok(iso.position[2] > 10)
  assert.ok(iso.near > 0)
  assert.ok(iso.far > iso.near)

  const top = cameraPresetPose(model, 'top')
  assert.ok(top.position[2] > 10)
  assert.ok(top.position[1] < 0 && Math.abs(top.position[1]) < top.position[2] * 0.01)
  assert.equal(top.position[0], 0)

  const front = cameraPresetPose(model, 'front')
  assert.equal(front.position[0], 0)
  assert.ok(front.position[1] < 0)
  assert.equal(front.position[2], 10)

  const side = cameraPresetPose(model, 'side')
  assert.ok(side.position[0] > 0)
  assert.equal(side.position[1], 0)
  assert.equal(side.position[2], 10)
})

test('cameraPresetPose falls back to iso and handles missing bbox', () => {
  const model = bbox([-1, -1, 0], [1, 1, 2])
  assert.deepEqual(cameraPresetPose(model, 'unknown'), cameraPresetPose(model, 'iso'))
  const empty = cameraPresetPose(null, 'iso')
  assert.ok(empty.position.every(Number.isFinite))
  assert.deepEqual(empty.target, [0, 0, 0])
})

test('computeMeasurement returns deltas, midpoint, distance, and label', () => {
  const result = computeMeasurement([0, 0, 0], [30, 30, 0])
  assert.deepEqual(result.p1, [0, 0, 0])
  assert.deepEqual(result.p2, [30, 30, 0])
  assert.equal(result.dx, 30)
  assert.equal(result.dy, 30)
  assert.equal(result.dz, 0)
  assert.equal(result.distance, Math.hypot(30, 30))
  assert.deepEqual(result.midpoint, [15, 15, 0])
  assert.equal(result.label, '42.43 mm · ΔX 30.0 · ΔY 30.0 · ΔZ 0.0')

  const diagonal = computeMeasurement([10, 10, 10], [-2.5, 14, 3])
  assert.equal(diagonal.dx, -12.5)
  assert.equal(diagonal.dy, 4)
  assert.equal(diagonal.dz, -7)
  assert.equal(
    diagonal.label,
    `${Math.hypot(-12.5, 4, -7).toFixed(2)} mm · ΔX -12.5 · ΔY 4.0 · ΔZ -7.0`
  )
})

test('sectionPlaneBounds pads each axis by 0.5 mm', () => {
  const model = bbox([-10, 0, 2], [10, 20, 32])
  assert.deepEqual(sectionPlaneBounds(model, 'z'), { min: 1.5, max: 32.5, span: 31 })
  assert.deepEqual(sectionPlaneBounds(model, 'x'), { min: -10.5, max: 10.5, span: 21 })
  assert.deepEqual(sectionPlaneBounds(model, 'y'), { min: -0.5, max: 20.5, span: 21 })
  assert.deepEqual(sectionPlaneBounds(model, 'Z'), { min: 1.5, max: 32.5, span: 31 })
  assert.deepEqual(sectionPlaneBounds(model, 'bogus'), { min: 1.5, max: 32.5, span: 31 })
  assert.deepEqual(sectionPlaneBounds(null, 'z'), { min: -0.5, max: 0.5, span: 1 })
})

test('sectionPlaneEquation keeps the expected side for each axis and flip', () => {
  assert.deepEqual(sectionPlaneEquation('z', 5, false), { normal: [0, 0, -1], constant: 5 })
  assert.deepEqual(sectionPlaneEquation('z', 5, true), { normal: [0, 0, 1], constant: -5 })
  assert.deepEqual(sectionPlaneEquation('x', 2.5, false), { normal: [-1, 0, 0], constant: 2.5 })
  assert.deepEqual(sectionPlaneEquation('x', 2.5, true), { normal: [1, 0, 0], constant: -2.5 })
  assert.deepEqual(sectionPlaneEquation('y', -3, false), { normal: [0, -1, 0], constant: -3 })
  assert.deepEqual(sectionPlaneEquation('y', -3, true), { normal: [0, 1, 0], constant: 3 })
  // Unflipped plane keeps coord <= position: normal.p + constant >= 0.
  const eq = sectionPlaneEquation('z', 5, false)
  assert.ok(eq.normal[2] * 4 + eq.constant >= 0)
  assert.ok(eq.normal[2] * 6 + eq.constant < 0)
})

test('formatSlicePrintBlock formats a complete clean request without warnings', () => {
  const model = bbox([-50, -40, 0], [50, 40, 20])
  const metrics = { bbox: model, volume: 1900000, watertight: true }
  const fit = evaluateBedFit(model, 'a1-p1s-x1c')
  const block = formatSlicePrintBlock({
    design: 'bracket',
    printer: { id: 'a1-p1s-x1c', label: 'A1 / P1S / X1C', shortLabel: 'A1/P1S/X1C (256)', size: [256, 256, 256] },
    metrics,
    fit,
    changed: []
  })
  const lines = block.split('\n')
  assert.equal(lines[0], '[Slice & print request]')
  assert.match(block, /design: bracket/)
  assert.match(block, /printer: A1 \/ P1S \/ X1C · bed 256 × 256 × 256 mm/)
  assert.match(block, /model: 100 × 80 × 20 mm · volume 1900000 mm³ · watertight/)
  assert.match(block, /bed fit: Fits A1\/P1S\/X1C \(256\)/)
  assert.doesNotMatch(block, /WARNING:/)
  assert.match(block, /headless Bambu Studio CLI or helper scripts on another machine/)
  assert.match(block, /state what will run and confirm first/)
  assert.match(block, /print time and filament usage/)
  assert.match(block, /wait for explicit user go/)
})

test('formatSlicePrintBlock emits all warnings and accepts printer ids/off', () => {
  const model = bbox([0, 0, -2], [300, 260, 300])
  const metrics = { bbox: model, volume: 12345.678, watertight: false }
  const block = formatSlicePrintBlock({
    design: 'too-big',
    printer: 'a1-p1s-x1c',
    metrics,
    changed: [
      { name: 'width', value: 300, saved: 20 },
      { name: 'label', value: 'foo', saved: 'bar' }
    ]
  })
  assert.match(block, /WARNING: unsaved parameter tweaks \(width=300 \(was 20\), label="foo" \(was "bar"\)\)/)
  assert.match(block, /WARNING: mesh is not watertight/)
  assert.match(block, /WARNING: model overflows build plate \(X 300 > 256 mm, Y 260 > 256 mm, Z 302 > 256 mm\)/)
  assert.match(block, /WARNING: model extends below Z = 0 \(Z < 0, min Z -2 mm\)/)

  const offBlock = formatSlicePrintBlock({
    design: 'x',
    printer: 'off',
    metrics: { bbox: model, volume: 1, watertight: true },
    fit: {
      active: false,
      fits: true,
      overflowAxes: [],
      belowBed: false,
      summary: 'Build plate off'
    }
  })
  assert.match(offBlock, /printer: Off \(build-plate check disabled\)/)
  assert.match(offBlock, /bed fit: build plate off/)
})

test('formatSlicePrintBlock tolerates missing payload fields', () => {
  const block = formatSlicePrintBlock({})
  assert.equal(block.split('\n')[0], '[Slice & print request]')
  assert.match(block, /design: unknown/)
  assert.match(block, /printer: A1 \/ P1S \/ X1C · bed 256 × 256 × 256 mm/)
  assert.match(block, /model: metrics unavailable/)
  assert.match(block, /print time and filament usage/)
  assert.equal(formatSlicePrintBlock(null).startsWith('[Slice & print request]'), true)
})

test('formatSlicePrintBlock derives fit from bbox when no fit payload is given', () => {
  const model = bbox([0, 0, 0], [100, 100, 100])
  const block = formatSlicePrintBlock({
    design: 'derived',
    printer: 'h2d',
    metrics: { bbox: model, volume: 1000, watertight: true }
  })
  assert.match(block, /printer: H2D · bed 350 × 320 × 325 mm/)
  assert.match(block, /bed fit: Fits H2D \(350×320\)/)
})

test('isHexColor validates six-digit hex strings and normalizeHexColor uppercases', () => {
  assert.equal(isHexColor('#a1b2c3'), true)
  assert.equal(isHexColor('  #ABCDEF  '), true)
  assert.equal(isHexColor('#abc'), false)
  assert.equal(isHexColor('a1b2c3'), false)
  assert.equal(isHexColor('#a1b2c'), false)
  assert.equal(isHexColor('#a1b2g3'), false)
  assert.equal(isHexColor(''), false)
  assert.equal(isHexColor(null), false)
  assert.equal(isHexColor(123), false)

  assert.equal(normalizeHexColor(' #a1b2c3 '), '#A1B2C3')
  assert.equal(normalizeHexColor('#00ffaa'), '#00FFAA')
  assert.equal(normalizeHexColor('#abc'), null)
  assert.equal(normalizeHexColor('blue'), null)
  assert.equal(normalizeHexColor(null), null)
  assert.equal(normalizeHexColor(42), null)
})

test('normalizeParamOptions normalizes strings and Customizer option objects', () => {
  const options = [
    'Low',
    { name: 'Medium', value: 'med' },
    { name: 'High', value: 3 },
    null,
    undefined,
    { value: 'raw-only' }
  ]
  assert.deepEqual(normalizeParamOptions(options), [
    { label: 'Low', value: 'Low' },
    { label: 'Medium', value: 'med' },
    { label: 'High', value: 3 },
    { label: 'raw-only', value: 'raw-only' }
  ])
  assert.deepEqual(normalizeParamOptions(null), [])
  assert.deepEqual(normalizeParamOptions('nope'), [])
  assert.deepEqual(normalizeParamOptions([]), [])
})

test('filterNotesForAsk returns open notes by default and selected notes when requested', () => {
  const notes = [
    { id: 'a', point: [0, 0, 0], text: 'open one' },
    { id: 'b', point: [1, 1, 1], text: 'done one', done: true },
    { id: 'c', point: [2, 2, 2], text: 'open two' }
  ]
  assert.deepEqual(
    filterNotesForAsk(notes, []).map(note => note.id),
    ['a', 'c']
  )
  assert.deepEqual(
    filterNotesForAsk(notes, ['b']).map(note => note.id),
    ['b']
  )
  assert.deepEqual(
    filterNotesForAsk(notes, ['a', 'c']).map(note => note.id),
    ['a', 'c']
  )
  assert.deepEqual(
    filterNotesForAsk(notes, new Set(['b'])).map(note => note.id),
    ['b']
  )
  assert.deepEqual(
    filterNotesForAsk(notes, 'b').map(note => note.id),
    ['b']
  )
  assert.deepEqual(filterNotesForAsk(null, []), [])
})

test('formatAskHermesBlock formats design, changed params, and filtered notes', () => {
  const block = formatAskHermesBlock({
    design: 'bracket',
    changed: [
      { name: 'width', value: 30, saved: 20 },
      { name: 'label', value: 'foo', saved: 'bar' }
    ],
    notes: [
      { id: 'n1', point: [1, 2, 3], text: 'fix  wall\nheight' },
      { id: 'n2', point: [4, 5, 6], text: 'done note', done: true }
    ],
    selectedNoteIds: []
  })
  assert.equal(
    block,
    [
      '[3D model tweak request]',
      'design: bracket · params: width=30 (was 20), label="foo" (was "bar")',
      'note (1.0, 2.0, 3.0) — fix wall height'
    ].join('\n')
  )

  const selectedDone = formatAskHermesBlock({
    design: 'bracket',
    changed: [],
    notes: [
      { id: 'n1', point: [1, 2, 3], text: 'open note' },
      { id: 'n2', point: [4, 5, 6], text: 'done note', done: true }
    ],
    selectedNoteIds: ['n2']
  })
  assert.equal(
    selectedDone,
    [
      '[3D model tweak request]',
      'design: bracket',
      'note (4.0, 5.0, 6.0) — done note'
    ].join('\n')
  )

  const fallback = formatAskHermesBlock({})
  assert.equal(fallback, '[3D model tweak request]\ndesign: unknown')

  const fromParams = formatAskHermesBlock({
    design: 'cup',
    params: { changed: [{ name: 'r', value: '5', saved: 4 }] },
    note: { point: [0, 0, 0], text: 'single note' }
  })
  assert.equal(
    fromParams,
    [
      '[3D model tweak request]',
      'design: cup · params: r="5" (was 4)',
      'note (0.0, 0.0, 0.0) — single note'
    ].join('\n')
  )
})

test('presetValuesDiff merges and coerces preset values over saved defaults', () => {
  const saved = {
    width: 20,
    enabled: false,
    label: 'cube',
    color: '#ff0000',
    scale: 1.5
  }
  const preset = {
    width: '35',
    enabled: 'true',
    label: 123,
    color: '#00ffaa',
    scale: 'nope',
    extra: 'kept'
  }
  assert.deepEqual(presetValuesDiff(preset, saved), {
    width: 35,
    enabled: true,
    label: '123',
    color: '#00FFAA',
    scale: 1.5,
    extra: 'kept'
  })
  assert.deepEqual(
    presetValuesDiff({ flag: 1, count: '7' }, [
      { name: 'flag', value: false },
      { name: 'count', value: 2 }
    ]),
    { flag: true, count: 7 }
  )
  assert.deepEqual(presetValuesDiff(null, null), {})
  assert.deepEqual(
    presetValuesDiff({ color: 'not-a-color' }, { color: '#112233' }),
    { color: '#112233' }
  )
})

test('formatDiagnostics trims, deduplicates, and counts warnings and echoes', () => {
  const diag = formatDiagnostics(
    ['  warn one ', 'warn one', '', null, 'warn two'],
    ['echo a', ' echo a ', 'echo b']
  )
  assert.deepEqual(diag, {
    warnings: ['warn one', 'warn two'],
    echoes: ['echo a', 'echo b'],
    totalCount: 4,
    hasWarnings: true
  })
  const empty = formatDiagnostics(['', '   '], [])
  assert.deepEqual(empty, {
    warnings: [],
    echoes: [],
    totalCount: 0,
    hasWarnings: false
  })
  assert.deepEqual(formatDiagnostics('line one\nline two', null), {
    warnings: ['line one', 'line two'],
    echoes: [],
    totalCount: 2,
    hasWarnings: true
  })
})

test('suggestImportDesignName produces valid design slugs', () => {
  assert.equal(suggestImportDesignName('My Part (v2).STL'), 'my-part-v2')
  assert.equal(suggestImportDesignName('C:\\models\\Widget.STL'), 'widget')
  assert.equal(suggestImportDesignName('/tmp/Bracket v1.3mf'), 'bracket-v1')
  assert.equal(suggestImportDesignName('###.stl'), 'imported-model')
  assert.equal(suggestImportDesignName(''), 'imported-model')
  assert.equal(suggestImportDesignName(null), 'imported-model')
  const longName = `${'A'.repeat(120)}.stl`
  const longSlug = suggestImportDesignName(longName)
  assert.ok(longSlug.length <= 64)
  assert.match(longSlug, /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/)
  assert.match(suggestImportDesignName('My Part (v2).STL'), /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/)
})

test('createRenderCoalescer debounces and runs only the latest payload', async () => {
  const calls = []
  const results = []
  const errors = []
  const superseded = []
  const coalescer = createRenderCoalescer({
    debounceMs: 15,
    execute: async payload => {
      calls.push(payload)
      return { ok: true, payload }
    },
    onResult: (result, payload) => results.push({ result, payload }),
    onError: err => errors.push(err),
    onSuperseded: info => superseded.push(info)
  })
  coalescer.schedule({ n: 1 })
  coalescer.schedule({ n: 2 })
  coalescer.schedule({ n: 3 })
  assert.equal(coalescer.isPending(), true)
  await sleep(35)
  assert.deepEqual(calls, [{ n: 3 }])
  assert.deepEqual(results, [{ result: { ok: true, payload: { n: 3 } }, payload: { n: 3 } }])
  assert.equal(errors.length, 0)
  assert.equal(superseded.length, 0)
  assert.equal(coalescer.isPending(), false)
})

test('createRenderCoalescer runs in-flight latest-wins with one trailing request', async () => {
  const gates = []
  const results = []
  const errors = []
  const superseded = []
  const coalescer = createRenderCoalescer({
    debounceMs: 1000,
    execute: payload =>
      new Promise(resolve => {
        gates.push({ payload, resolve })
      }),
    onResult: (result, payload) => results.push({ result, payload }),
    onError: err => errors.push(err),
    onSuperseded: info => superseded.push(info)
  })
  const first = coalescer.runNow({ n: 1 })
  assert.equal(gates.length, 1)
  const second = coalescer.runNow({ n: 2 })
  const third = coalescer.runNow({ n: 3 })
  assert.equal(gates.length, 1)
  assert.equal(coalescer.isPending(), true)

  gates[0].resolve({ stale: true })
  await sleep(0)
  assert.equal(gates.length, 2)
  assert.deepEqual(gates[1].payload, { n: 3 })
  assert.equal(superseded.length, 1)
  assert.equal(superseded[0].reason, 'stale')
  assert.equal(superseded[0].payload.n, 1)

  gates[1].resolve({ fresh: true })
  const [firstValue, secondValue, thirdValue] = await Promise.all([first, second, third])
  assert.equal(firstValue, null)
  assert.equal(secondValue, null)
  assert.deepEqual(thirdValue, { fresh: true })
  assert.deepEqual(results, [{ result: { fresh: true }, payload: { n: 3 } }])
  assert.equal(errors.length, 0)
  assert.equal(coalescer.isPending(), false)
})

test('createRenderCoalescer silently treats superseded render errors and results', async () => {
  const errors = []
  const superseded = []
  const resultCallbacks = []
  const errorCoalescer = createRenderCoalescer({
    debounceMs: 1,
    execute: async () => {
      const err = new Error('superseded')
      err.status = 409
      err.code = 'render_superseded'
      throw err
    },
    onResult: result => resultCallbacks.push(result),
    onError: err => errors.push(err),
    onSuperseded: info => superseded.push(info)
  })
  const value = await errorCoalescer.runNow({ n: 1 })
  assert.equal(value, null)
  assert.equal(errors.length, 0)
  assert.equal(resultCallbacks.length, 0)
  assert.equal(superseded.length, 1)
  assert.equal(superseded[0].reason, 'superseded')
  assert.equal(superseded[0].error.code, 'render_superseded')

  const resultSuperseded = []
  const resultCoalescer = createRenderCoalescer({
    debounceMs: 1,
    execute: async () => ({ ok: false, error: 'render_superseded' }),
    onError: err => errors.push(err),
    onSuperseded: info => resultSuperseded.push(info),
    onResult: result => resultCallbacks.push(result)
  })
  await resultCoalescer.runNow({ n: 2 })
  assert.equal(errors.length, 0)
  assert.equal(resultCallbacks.length, 0)
  assert.equal(resultSuperseded.length, 1)
  assert.equal(resultSuperseded[0].reason, 'superseded')
})

test('createRenderCoalescer reports ordinary failures and supports cancel', async () => {
  const errors = []
  const superseded = []
  const coalescer = createRenderCoalescer({
    debounceMs: 1,
    execute: async () => {
      throw new Error('boom')
    },
    onError: err => errors.push(err.message),
    onSuperseded: info => superseded.push(info)
  })
  const value = await coalescer.runNow({ n: 1 })
  assert.equal(value, null)
  assert.deepEqual(errors, ['boom'])
  assert.equal(superseded.length, 0)

  let calls = 0
  const scheduled = createRenderCoalescer({
    debounceMs: 15,
    execute: async payload => {
      calls += 1
      return payload
    }
  })
  const pending = scheduled.schedule({ n: 1 })
  assert.equal(scheduled.isPending(), true)
  scheduled.cancel()
  assert.equal(scheduled.isPending(), false)
  assert.equal(await pending, null)
  await sleep(30)
  assert.equal(calls, 0)
})

test('createRenderCoalescer runNow cancels a pending debounce timer', async () => {
  const calls = []
  const coalescer = createRenderCoalescer({
    debounceMs: 30,
    execute: async payload => {
      calls.push(payload)
      return payload
    }
  })
  coalescer.schedule({ n: 1 })
  const value = await coalescer.runNow({ n: 2 })
  assert.deepEqual(value, { n: 2 })
  await sleep(45)
  assert.deepEqual(calls, [{ n: 2 }])
  assert.equal(coalescer.isPending(), false)
})
