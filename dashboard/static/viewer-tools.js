// Pure zero-dependency viewer helpers shared by the browser viewer and Node tests.
// No DOM, no network, no imports.

export const PRINTER_PROFILES = {
  'a1-mini': {
    id: 'a1-mini',
    label: 'A1 mini',
    shortLabel: 'A1 mini (180)',
    size: [180, 180, 180]
  },
  'a1-p1s-x1c': {
    id: 'a1-p1s-x1c',
    label: 'A1 / P1S / X1C',
    shortLabel: 'A1/P1S/X1C (256)',
    size: [256, 256, 256]
  },
  h2d: {
    id: 'h2d',
    label: 'H2D',
    shortLabel: 'H2D (350×320)',
    size: [350, 320, 325]
  },
  off: {
    id: 'off',
    label: 'Off',
    shortLabel: 'Off',
    size: null
  }
}

export function normalizePrinterModel(raw) {
  const text = typeof raw === 'string' ? raw.trim().toLowerCase() : ''
  const compact = text.replace(/[\s_-]+/g, '')
  if (compact === 'a1mini' || compact === 'mini') return 'a1-mini'
  if (compact === 'h2d') return 'h2d'
  if (compact === 'off' || compact === 'none') return 'off'
  return 'a1-p1s-x1c'
}

export function getPrinterProfile(id) {
  if (typeof id === 'string' && Object.prototype.hasOwnProperty.call(PRINTER_PROFILES, id)) {
    return PRINTER_PROFILES[id]
  }
  return PRINTER_PROFILES['a1-p1s-x1c']
}

function bboxVectors(bbox) {
  if (!bbox || typeof bbox !== 'object') return null
  const min = Array.isArray(bbox.min) && bbox.min.length >= 3 ? bbox.min.map(Number) : null
  const max = Array.isArray(bbox.max) && bbox.max.length >= 3 ? bbox.max.map(Number) : null
  if (!min || !max) return null
  if (![...min, ...max].every(value => Number.isFinite(value))) return null
  const size =
    Array.isArray(bbox.size) && bbox.size.length >= 3
      ? bbox.size.map(Number)
      : [max[0] - min[0], max[1] - min[1], max[2] - min[2]]
  if (!size.every(value => Number.isFinite(value))) {
    return { min, max, size: [max[0] - min[0], max[1] - min[1], max[2] - min[2]] }
  }
  return { min, max, size }
}

export function computeBedCenter(bbox, profile) {
  const resolved = typeof profile === 'string' ? getPrinterProfile(profile) : profile
  if (!resolved || !Array.isArray(resolved.size) || resolved.size.length < 2) return [0, 0]
  if (resolved.size[0] === null || resolved.size[1] === null) return [0, 0]
  const vectors = bboxVectors(bbox)
  if (!vectors) return [0, 0]
  const bedX = Number(resolved.size[0])
  const bedY = Number(resolved.size[1])
  if (!Number.isFinite(bedX) || !Number.isFinite(bedY) || bedX <= 0 || bedY <= 0) return [0, 0]
  const { min, max, size } = vectors
  if (
    min[0] >= -bedX / 2 &&
    max[0] <= bedX / 2 &&
    min[1] >= -bedY / 2 &&
    max[1] <= bedY / 2
  ) {
    return [0, 0]
  }
  if (size[0] <= bedX && size[1] <= bedY) {
    return [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2]
  }
  return [0, 0]
}

function formatNumber(value, digits = 2) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  const fixed = value.toFixed(digits)
  return fixed.replace(/\.?0+$/, '') || '0'
}

export function evaluateBedFit(bbox, profileOrId) {
  const profile =
    profileOrId && typeof profileOrId === 'object'
      ? profileOrId
      : getPrinterProfile(typeof profileOrId === 'string' ? profileOrId : '')
  const active = Boolean(
    profile &&
      profile.id !== 'off' &&
      Array.isArray(profile.size) &&
      profile.size.length >= 3 &&
      profile.size.every(value => typeof value === 'number' && Number.isFinite(value) && value > 0)
  )
  if (!active) {
    return {
      active: false,
      profile,
      fits: true,
      overflowAxes: [],
      belowBed: false,
      bedCenter: [0, 0],
      summary: 'Build plate off'
    }
  }
  const vectors = bboxVectors(bbox)
  if (!vectors) {
    return {
      active: true,
      profile,
      fits: true,
      overflowAxes: [],
      belowBed: false,
      bedCenter: [0, 0],
      summary: `Fits ${profile.shortLabel}`
    }
  }
  const { min, size } = vectors
  const axes = ['X', 'Y', 'Z']
  const overflowAxes = []
  for (let index = 0; index < 3; index += 1) {
    if (size[index] > profile.size[index]) {
      overflowAxes.push({
        axis: axes[index],
        modelMm: size[index],
        bedMm: profile.size[index]
      })
    }
  }
  const fits = overflowAxes.length === 0
  const belowBed = min[2] < -0.05
  const bedCenter = computeBedCenter(bbox, profile)
  const summary = fits
    ? `Fits ${profile.shortLabel}`
    : `Overflow: ${overflowAxes
        .map(
          entry =>
            `${entry.axis} ${formatNumber(entry.modelMm)} > ${formatNumber(entry.bedMm)} mm`
        )
        .join(', ')}`
  return {
    active,
    profile,
    fits,
    overflowAxes,
    belowBed,
    bedCenter,
    summary
  }
}

const CAMERA_DIRECTIONS = {
  iso: [1, -1.15, 0.85],
  top: [0, -0.001, 1],
  front: [0, -1, 0],
  side: [1, 0, 0]
}

export function cameraPresetPose(bbox, preset) {
  const vectors = bboxVectors(bbox) || { min: [0, 0, 0], max: [0, 0, 0], size: [0, 0, 0] }
  const { min, max, size } = vectors
  const target = [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2]
  const maxDim = Math.max(size[0], size[1], size[2], 1)
  const distance = maxDim * 2.4
  const direction = CAMERA_DIRECTIONS[preset] || CAMERA_DIRECTIONS.iso
  const length = Math.hypot(direction[0], direction[1], direction[2]) || 1
  const position = [
    target[0] + (direction[0] / length) * distance,
    target[1] + (direction[1] / length) * distance,
    target[2] + (direction[2] / length) * distance
  ]
  const near = Math.max(distance / 1000, 0.01)
  const far = Math.max(distance * 100, 1000)
  return { position, target, near, far }
}

function numberTriple(point) {
  const source = Array.isArray(point) ? point : []
  return [0, 1, 2].map(index => {
    const value = Number(source[index])
    return Number.isFinite(value) ? value : 0
  })
}

export function computeMeasurement(p1, p2) {
  const a = numberTriple(p1)
  const b = numberTriple(p2)
  const dx = b[0] - a[0]
  const dy = b[1] - a[1]
  const dz = b[2] - a[2]
  const distance = Math.hypot(dx, dy, dz)
  const midpoint = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2]
  const label = `${distance.toFixed(2)} mm · ΔX ${dx.toFixed(1)} · ΔY ${dy.toFixed(1)} · ΔZ ${dz.toFixed(1)}`
  return { p1: a, p2: b, dx, dy, dz, distance, midpoint, label }
}

const AXIS_INDEX = { x: 0, y: 1, z: 2 }

function normalizeAxis(axis) {
  const key = typeof axis === 'string' ? axis.trim().toLowerCase() : ''
  return Object.prototype.hasOwnProperty.call(AXIS_INDEX, key) ? key : 'z'
}

export function sectionPlaneBounds(bbox, axis) {
  const key = normalizeAxis(axis)
  const index = AXIS_INDEX[key]
  const vectors = bboxVectors(bbox)
  const min = vectors ? vectors.min[index] - 0.5 : 0 - 0.5
  const max = vectors ? vectors.max[index] + 0.5 : 0 + 0.5
  return { min, max, span: max - min }
}

export function sectionPlaneEquation(axis, positionMm, flipped) {
  const key = normalizeAxis(axis)
  const index = AXIS_INDEX[key]
  const value = Number(positionMm)
  const pos = Number.isFinite(value) ? value : 0
  const normal = [0, 0, 0]
  if (flipped) {
    normal[index] = 1
    return { normal, constant: -pos }
  }
  normal[index] = -1
  return { normal, constant: pos }
}

function formatValue(value) {
  if (typeof value === 'string') return JSON.stringify(value)
  if (value === undefined || value === null) return '—'
  return String(value)
}

function resolvePrinterPayload(rawPrinter) {
  if (rawPrinter && typeof rawPrinter === 'object') {
    if (typeof rawPrinter.id === 'string' && Object.prototype.hasOwnProperty.call(PRINTER_PROFILES, rawPrinter.id)) {
      return PRINTER_PROFILES[rawPrinter.id]
    }
    if (Array.isArray(rawPrinter.size) || rawPrinter.size === null) {
      return {
        id: typeof rawPrinter.id === 'string' ? rawPrinter.id : 'custom',
        label:
          typeof rawPrinter.label === 'string' && rawPrinter.label
            ? rawPrinter.label
            : typeof rawPrinter.id === 'string'
              ? rawPrinter.id
              : 'Custom',
        shortLabel:
          typeof rawPrinter.shortLabel === 'string' && rawPrinter.shortLabel
            ? rawPrinter.shortLabel
            : typeof rawPrinter.label === 'string'
              ? rawPrinter.label
              : 'Custom',
        size: rawPrinter.size
      }
    }
    return getPrinterProfile('')
  }
  if (typeof rawPrinter === 'string') return getPrinterProfile(rawPrinter)
  return getPrinterProfile('')
}

export function formatSlicePrintBlock(payload) {
  const data = payload && typeof payload === 'object' ? payload : {}
  const lines = ['[Slice & print request]']
  const design = typeof data.design === 'string' && data.design ? data.design : 'unknown'
  lines.push(`design: ${design}`)

  const profile = resolvePrinterPayload(data.printer)
  if (profile && Array.isArray(profile.size) && profile.size.length >= 3) {
    const bedDims = profile.size.map(value => formatNumber(value)).join(' × ')
    lines.push(`printer: ${profile.label} · bed ${bedDims} mm`)
  } else {
    lines.push(`printer: ${profile && profile.label ? profile.label : 'Off'} (build-plate check disabled)`)
  }

  const metrics =
    data.metrics && typeof data.metrics === 'object'
      ? data.metrics
      : data.bbox && typeof data.bbox === 'object'
        ? data
        : null
  const bbox = metrics ? bboxVectors(metrics.bbox) : null
  if (metrics) {
    const parts = []
    if (bbox) {
      parts.push(`${bbox.size.map(value => formatNumber(value)).join(' × ')} mm`)
    }
    if (typeof metrics.volume === 'number' && Number.isFinite(metrics.volume)) {
      parts.push(`volume ${formatNumber(metrics.volume, 1)} mm³`)
    }
    if (typeof metrics.watertight === 'boolean') {
      parts.push(metrics.watertight ? 'watertight' : 'NOT watertight')
    }
    lines.push(`model: ${parts.length > 0 ? parts.join(' · ') : 'metrics unavailable'}`)
  } else {
    lines.push('model: metrics unavailable')
  }

  const fit =
    data.fit && typeof data.fit === 'object'
      ? data.fit
      : evaluateBedFit(bbox, profile)
  if (fit.active) {
    lines.push(`bed fit: ${fit.summary}`)
  } else {
    lines.push('bed fit: build plate off')
  }

  const changed = Array.isArray(data.changed) ? data.changed : []
  if (changed.length > 0) {
    const parts = changed
      .map(entry => {
        if (typeof entry === 'string') return entry
        if (!entry || typeof entry !== 'object' || typeof entry.name !== 'string') return null
        return `${entry.name}=${formatValue(entry.value)} (was ${formatValue(entry.saved)})`
      })
      .filter(Boolean)
    if (parts.length > 0) {
      lines.push(
        `WARNING: unsaved parameter tweaks (${parts.join(', ')}) — save to .scad so the sliced source matches.`
      )
    }
  }

  if (metrics && metrics.watertight === false) {
    lines.push('WARNING: mesh is not watertight — repair or inspect before slicing.')
  }

  if (fit && Array.isArray(fit.overflowAxes) && fit.overflowAxes.length > 0) {
    const parts = fit.overflowAxes.map(
      entry =>
        `${entry.axis} ${formatNumber(entry.modelMm)} > ${formatNumber(entry.bedMm)} mm`
    )
    lines.push(`WARNING: model overflows build plate (${parts.join(', ')}).`)
  }

  if (fit && fit.belowBed) {
    const minZ = bbox ? formatNumber(bbox.min[2]) : '—'
    lines.push(
      `WARNING: model extends below Z = 0 (Z < 0, min Z ${minZ} mm) — reorient or lay flat before slicing.`
    )
  }

  lines.push(
    'If slicing requires headless Bambu Studio CLI or helper scripts on another machine, state what will run and confirm first (or let me slice the downloaded STL in Bambu Studio GUI). Report estimated print time and filament usage, then wait for explicit user go before starting any print (never auto-send or auto-start).'
  )
  return lines.join('\n')
}
