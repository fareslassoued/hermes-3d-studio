import * as sdk from '@hermes/plugin-sdk'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const PLUGIN_ID = '3d-studio'
const PANES_AREA = sdk.PANES_AREA
const SandboxedFrame = sdk.SandboxedFrame
const host = sdk.host
const useQuery = sdk.useQuery
const useTheme = sdk.useTheme

const DESIGN_ATTR_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/
const POLL_INTERVAL_MS = 2000

const $paneSelectedDesign = typeof sdk.atom === 'function' ? sdk.atom(null) : null

const THEME_TOKEN_MAP = {
  '--ui-text-primary': 'var(--ui-text-primary, var(--dt-foreground, var(--foreground, CanvasText)))',
  '--foreground': 'var(--ui-text-primary, var(--dt-foreground, var(--foreground, CanvasText)))',
  '--ui-text-secondary': 'var(--ui-text-secondary, var(--dt-muted-foreground, var(--muted-foreground, GrayText)))',
  '--muted-foreground': 'var(--ui-text-secondary, var(--dt-muted-foreground, var(--muted-foreground, GrayText)))',
  '--ui-text-tertiary': 'var(--ui-text-tertiary, var(--dt-muted-foreground, var(--muted-foreground, GrayText)))',
  '--ui-text-quaternary': 'var(--ui-text-quaternary, var(--ui-text-tertiary, var(--dt-muted-foreground, GrayText)))',
  '--ui-accent': 'var(--ui-accent, var(--dt-primary, var(--accent, Highlight)))',
  '--accent': 'var(--ui-accent, var(--dt-primary, var(--accent, Highlight)))',
  '--ui-stroke-primary': 'var(--ui-stroke-primary, var(--dt-border, var(--border, GrayText)))',
  '--ui-stroke-secondary': 'var(--ui-stroke-secondary, var(--dt-border, var(--border, GrayText)))',
  '--border': 'var(--ui-stroke-secondary, var(--dt-border, var(--border, GrayText)))',
  '--ui-stroke-tertiary': 'var(--ui-stroke-tertiary, var(--ui-stroke-secondary, var(--dt-border, GrayText)))',
  '--ui-editor-surface-background': 'var(--ui-editor-surface-background, var(--ui-bg-editor, var(--ui-surface-background, var(--ui-bg-chrome, var(--dt-background, var(--background, Canvas))))))',
  '--ui-surface-background': 'var(--ui-editor-surface-background, var(--ui-bg-editor, var(--ui-surface-background, var(--ui-bg-chrome, var(--dt-background, var(--background, Canvas))))))',
  '--ui-bg-editor': 'var(--ui-editor-surface-background, var(--ui-bg-editor, var(--ui-surface-background, var(--ui-bg-chrome, var(--dt-background, var(--background, Canvas))))))',
  '--background': 'var(--ui-editor-surface-background, var(--ui-bg-editor, var(--ui-surface-background, var(--ui-bg-chrome, var(--dt-background, var(--background, Canvas))))))',
  '--ui-chat-surface-background': 'var(--ui-chat-surface-background, var(--ui-bg-chrome, var(--dt-background, var(--background, Canvas))))',
  '--ui-bg-card': 'var(--ui-bg-card, var(--ui-bg-elevated, var(--ui-bg-editor, var(--dt-card, var(--card, Canvas)))))',
  '--ui-bg-elevated': 'var(--ui-bg-card, var(--ui-bg-elevated, var(--ui-bg-editor, var(--dt-card, var(--card, Canvas)))))',
  '--card': 'var(--ui-bg-card, var(--ui-bg-elevated, var(--ui-bg-editor, var(--dt-card, var(--card, Canvas)))))',
  '--ui-red': 'var(--ui-red, var(--dt-destructive, var(--destructive, Mark)))',
  '--destructive': 'var(--ui-red, var(--dt-destructive, var(--destructive, Mark)))'
}

function setPaneSelectedDesign(name) {
  if ($paneSelectedDesign && typeof $paneSelectedDesign.set === 'function') {
    $paneSelectedDesign.set(name)
  }
}

function usePaneSelectedDesign() {
  if (typeof sdk.useValue === 'function' && $paneSelectedDesign) {
    return sdk.useValue($paneSelectedDesign)
  }
  return null
}

function usePaneVisibility(paneId) {
  const visibilityAtom = useMemo(() => {
    if (!sdk.host || typeof sdk.host.paneVisibility !== 'function') return null
    try {
      return sdk.host.paneVisibility(paneId)
    } catch (_err) {
      return null
    }
  }, [paneId])
  if (typeof sdk.useValue === 'function' && visibilityAtom) {
    return sdk.useValue(visibilityAtom)
  }
  return null
}

function readThemeVars(probeEl, themeColors) {
  const vars = {}
  if (probeEl && typeof getComputedStyle === 'function') {
    for (const [name, expr] of Object.entries(THEME_TOKEN_MAP)) {
      probeEl.style.color = ''
      probeEl.style.color = expr
      const resolved = getComputedStyle(probeEl).color.trim()
      if (resolved) vars[name] = resolved
    }
    probeEl.style.color = ''
    return vars
  }
  const c = themeColors && typeof themeColors === 'object' ? themeColors : null
  if (c) {
    if (c.foreground) {
      vars['--ui-text-primary'] = c.foreground
      vars['--foreground'] = c.foreground
    }
    if (c.mutedForeground) {
      vars['--ui-text-secondary'] = c.mutedForeground
      vars['--muted-foreground'] = c.mutedForeground
      vars['--ui-text-tertiary'] = c.mutedForeground
    }
    const accent = c.primary || c.ring
    if (accent) {
      vars['--ui-accent'] = accent
      vars['--accent'] = accent
    }
    if (c.border) {
      vars['--ui-stroke-secondary'] = c.border
      vars['--border'] = c.border
    }
    if (c.background) {
      vars['--ui-editor-surface-background'] = c.background
      vars['--ui-surface-background'] = c.background
      vars['--ui-bg-editor'] = c.background
      vars['--background'] = c.background
    }
    if (c.card) {
      vars['--ui-bg-card'] = c.card
      vars['--ui-bg-elevated'] = c.card
      vars['--card'] = c.card
    }
    if (c.destructive) {
      vars['--ui-red'] = c.destructive
      vars['--destructive'] = c.destructive
    }
  }
  return vars
}

function bytesToBase64(bytes) {
  const chunkSize = 32 * 1024
  let binary = ''
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const chunk = bytes.subarray(i, i + chunkSize)
    binary += String.fromCharCode.apply(null, chunk)
  }
  return btoa(binary)
}

function htmlToDataUrl(html) {
  const bytes = new TextEncoder().encode(html)
  return 'data:text/html;base64,' + bytesToBase64(bytes)
}

function encodeName(value) {
  return encodeURIComponent(typeof value === 'string' ? value : '')
}

const PRINTER_PROFILE_IDS = new Set(['a1-mini', 'a1-p1s-x1c', 'h2d', 'off'])

function readStoredPrinterProfile(ctx) {
  try {
    const value =
      ctx && ctx.storage && typeof ctx.storage.get === 'function'
        ? ctx.storage.get('printerProfile', '')
        : ''
    return typeof value === 'string' && PRINTER_PROFILE_IDS.has(value) ? value : ''
  } catch (_err) {
    return ''
  }
}

function storePrinterProfile(ctx, printer) {
  if (typeof printer !== 'string' || !PRINTER_PROFILE_IDS.has(printer)) return false
  try {
    ctx?.storage?.set?.('printerProfile', printer)
    return true
  } catch (_err) {
    return false
  }
}

const LAYOUT_MODE_STORAGE_KEY = '3d-studio:layout-mode'

function readStoredLayoutMode(ctx) {
  try {
    const value =
      ctx && ctx.storage && typeof ctx.storage.get === 'function'
        ? ctx.storage.get(LAYOUT_MODE_STORAGE_KEY, 'side')
        : 'side'
    return value === 'above' ? 'above' : 'side'
  } catch (_err) {
    return 'side'
  }
}

function storeLayoutMode(ctx, mode) {
  const value = mode === 'above' ? 'above' : 'side'
  try {
    ctx?.storage?.set?.(LAYOUT_MODE_STORAGE_KEY, value)
    return true
  } catch (_err) {
    return false
  }
}

function insertComposerBlock(block, targetSessionId, successTitle, successMessage, emptyMessage) {
  ;(async () => {
    try {
      const ok = await host.composer.insertText(targetSessionId, block, { mode: 'block' })
      if (ok) {
        host.composer.focus(targetSessionId)
        host.notify({
          kind: 'success',
          title: successTitle,
          message: successMessage
        })
      } else {
        host.notify({
          kind: 'warning',
          title: 'No active chat composer',
          message: emptyMessage
        })
      }
    } catch (err) {
      host.notify({
        kind: 'error',
        title: 'Unable to add to composer',
        message: err && typeof err.message === 'string' ? err.message : 'Composer request failed.'
      })
    }
  })()
}

function buildRestCall(action, payload) {
  const data = payload && typeof payload === 'object' ? payload : {}
  const name =
    typeof data.name === 'string'
      ? data.name
      : typeof data.design === 'string'
        ? data.design
        : ''
  if (action === 'designs') {
    return {
      path: `/designs${data.includeExamples ? '?include_examples=1' : ''}`,
      opts: { timeoutMs: 30000 }
    }
  }
  if (action === 'model') {
    const query = data.autoRender ? '?format=json&auto_render=1' : '?format=json'
    return {
      path: `/model/${encodeName(name)}${query}`,
      opts: { timeoutMs: data.autoRender ? 70000 : 30000 }
    }
  }
  if (action === 'design-source') {
    return {
      path: `/design/${encodeName(name)}`,
      opts: { timeoutMs: 70000 }
    }
  }
  if (action === 'apply' || action === 'render') {
    return {
      path: '/render',
      opts: {
        method: 'POST',
        body: {
          design: name,
          params: data.params && typeof data.params === 'object' ? data.params : {}
        },
        timeoutMs: 70000
      }
    }
  }
  if (action === 'save') {
    return {
      path: '/save',
      opts: {
        method: 'POST',
        body: {
          design: name,
          params: data.params && typeof data.params === 'object' ? data.params : {}
        },
        timeoutMs: 70000
      }
    }
  }
  if (action === 'save-source') {
    return {
      path: `/design/${encodeName(name)}/source`,
      opts: {
        method: 'POST',
        body: { scad: typeof data.scad === 'string' ? data.scad : '' },
        timeoutMs: 70000
      }
    }
  }
  if (action === 'notes-list') {
    return {
      path: `/notes/${encodeName(name)}`,
      opts: { timeoutMs: 30000 }
    }
  }
  if (action === 'notes-add') {
    return {
      path: `/notes/${encodeName(name)}`,
      opts: {
        method: 'POST',
        body: {
          point: Array.isArray(data.point) ? data.point : [],
          text: typeof data.text === 'string' ? data.text : '',
          author: typeof data.author === 'string' ? data.author : 'user'
        },
        timeoutMs: 30000
      }
    }
  }
  if (action === 'notes-delete') {
    const noteId =
      typeof data.noteId === 'string'
        ? data.noteId
        : typeof data.note_id === 'string'
          ? data.note_id
          : ''
    return {
      path: `/notes/${encodeName(name)}/${encodeURIComponent(noteId)}`,
      opts: { method: 'DELETE', timeoutMs: 30000 }
    }
  }
  if (action === 'versions-list') {
    return {
      path: `/versions/${encodeName(name)}`,
      opts: { timeoutMs: 30000 }
    }
  }
  if (action === 'version-preview' || action === 'version-restore') {
    const versionId =
      typeof data.versionId === 'string'
        ? data.versionId
        : typeof data.version_id === 'string'
          ? data.version_id
          : ''
    const suffix = action === 'version-preview' ? 'preview' : 'restore'
    return {
      path: `/versions/${encodeName(name)}/${encodeURIComponent(versionId)}/${suffix}`,
      opts: { method: 'POST', timeoutMs: 70000 }
    }
  }
  if (action === 'note-patch') {
    const design = typeof data.design === 'string' && data.design ? data.design : name
    const noteId =
      typeof data.noteId === 'string'
        ? data.noteId
        : typeof data.note_id === 'string'
          ? data.note_id
          : ''
    return {
      path: `/notes/${encodeName(design)}/${encodeURIComponent(noteId)}`,
      opts: {
        method: 'PATCH',
        body: { done: Boolean(data.done) },
        timeoutMs: 30000
      }
    }
  }
  if (action === 'export-3mf') {
    const design = typeof data.design === 'string' && data.design ? data.design : name
    const body = {
      format: 'json',
      single_spool: Boolean(data.singleSpool)
    }
    if (typeof data.printer === 'string' && data.printer) {
      body.printer = data.printer
    }
    if (data.params && typeof data.params === 'object' && !Array.isArray(data.params)) {
      body.params = data.params
    }
    return {
      path: `/export/${encodeName(design)}/3mf`,
      opts: { method: 'POST', body, timeoutMs: 180000 }
    }
  }
  if (action === 'presets-list') {
    const design = typeof data.design === 'string' && data.design ? data.design : name
    return {
      path: `/presets/${encodeName(design)}`,
      opts: { timeoutMs: 30000 }
    }
  }
  if (action === 'preset-save') {
    const design = typeof data.design === 'string' && data.design ? data.design : name
    const presetName = typeof data.name === 'string' ? data.name : ''
    return {
      path: `/presets/${encodeName(design)}`,
      opts: {
        method: 'POST',
        body: {
          name: presetName,
          params: data.params && typeof data.params === 'object' ? data.params : {}
        },
        timeoutMs: 30000
      }
    }
  }
  if (action === 'preset-delete') {
    const design = typeof data.design === 'string' && data.design ? data.design : name
    const presetName = typeof data.name === 'string' ? data.name : ''
    return {
      path: `/presets/${encodeName(design)}/${encodeURIComponent(presetName)}`,
      opts: { method: 'DELETE', timeoutMs: 30000 }
    }
  }
  if (action === 'design-import') {
    return {
      path: '/designs/import',
      opts: {
        method: 'POST',
        body: {
          name: typeof data.name === 'string' ? data.name : '',
          filename: typeof data.filename === 'string' ? data.filename : '',
          data_base64: typeof data.data_base64 === 'string' ? data.data_base64 : ''
        },
        timeoutMs: 120000
      }
    }
  }
  if (action === 'profiles-list') {
    return {
      path: '/profiles',
      opts: { timeoutMs: 30000 }
    }
  }
  throw new Error(`Unsupported action: ${String(action)}`)
}

function normalizeRestError(err) {
  const status = err && (err.status ?? err.statusCode)
  let body = err && err.body
  if (typeof body === 'string') {
    try {
      body = JSON.parse(body)
    } catch (_err) {
      body = null
    }
  }
  const rawMessage = err && typeof err.message === 'string' ? err.message : ''
  if (!body || typeof body !== 'object') {
    const brace = rawMessage.indexOf('{')
    if (brace >= 0) {
      try {
        const parsed = JSON.parse(rawMessage.slice(brace))
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) body = parsed
      } catch (_err) {
        body = null
      }
    }
  }
  if (!body || typeof body !== 'object') body = null
  const code = (body && body.error) || (err && err.code) || 'request_failed'
  const fallbackMessage = rawMessage.replace(/^\d{3}:\s*/, '')
  const message = (body && body.message) || fallbackMessage || 'Backend request failed.'
  return {
    status: typeof status === 'number' ? status : null,
    code,
    message,
    body: body || undefined
  }
}

function BackendUnavailable({ onRetry }) {
  return jsxs('div', {
    className: 'flex h-full flex-col items-center justify-center gap-2 p-6 text-center text-sm',
    style: {
      color: 'var(--ui-text-secondary, var(--muted-foreground, GrayText))',
      background: 'var(--ui-editor-surface-background, var(--ui-bg-chrome, var(--dt-background, var(--background, Canvas))))'
    },
    children: [
      jsx('div', {
        style: { color: 'var(--ui-text-primary, var(--foreground, CanvasText))', fontWeight: 600 },
        children: '3D backend unavailable'
      }),
      jsx('div', {
        children:
          'Enable the 3d-studio plugin for this agent and make sure its dashboard backend is mounted on the gateway.'
      }),
      jsx('button', {
        type: 'button',
        onClick: onRetry,
        style: {
          marginTop: '8px',
          padding: '4px 10px',
          borderRadius: '6px',
          border: '1px solid var(--ui-stroke-secondary, var(--border, GrayText))',
          color: 'var(--ui-text-primary, var(--foreground, CanvasText))',
          background: 'transparent',
          cursor: 'pointer'
        },
        children: 'Retry'
      })
    ]
  })
}

const buttonStyle = {
  border: '1px solid var(--ui-stroke-secondary, var(--border, GrayText))',
  borderRadius: '6px',
  padding: '2px 8px',
  color: 'var(--ui-text-primary, var(--foreground, CanvasText))',
  background: 'transparent',
  cursor: 'pointer',
  whiteSpace: 'nowrap'
}

const badgeStyle = {
  border: '1px solid var(--ui-stroke-secondary, var(--border, GrayText))',
  borderRadius: '999px',
  padding: '1px 6px',
  color: 'var(--ui-text-secondary, var(--muted-foreground, GrayText))',
  whiteSpace: 'nowrap'
}

function useViewerBundle(ctx) {
  return useQuery({
    queryKey: [PLUGIN_ID, 'viewer-bundle'],
    queryFn: () => ctx.rest('/viewer-bundle', { timeoutMs: 20000 }),
    staleTime: 0,
    refetchOnMount: 'always',
    retry: false
  })
}

const WORKSPACE_PANE_KEY = '3d-studio-viewer'
const WORKSPACE_PANE_ID = `plugin-workspace:${WORKSPACE_PANE_KEY}`
const FALLBACK_PANE_ID = `${PLUGIN_ID}:viewer`
const STORAGE_OPEN_KEY = 'paneOpen'
const $paneOpen = typeof sdk.atom === 'function' ? sdk.atom(false) : null
let activeWorkspaceCloser = null
let disposingPlugin = false

function supportsOpenWorkspace() {
  return Boolean(sdk.host && typeof sdk.host.openWorkspace === 'function')
}

function activePaneId() {
  return supportsOpenWorkspace() ? WORKSPACE_PANE_ID : FALLBACK_PANE_ID
}

function isPaneVisible(paneId) {
  try {
    const visibilityAtom =
      sdk.host && typeof sdk.host.paneVisibility === 'function'
        ? sdk.host.paneVisibility(paneId)
        : null
    return Boolean(visibilityAtom && typeof visibilityAtom.get === 'function' && visibilityAtom.get())
  } catch (_err) {
    return false
  }
}

function isViewerPaneVisible() {
  if (supportsOpenWorkspace()) {
    return Boolean(activeWorkspaceCloser && isPaneVisible(WORKSPACE_PANE_ID))
  }
  return isPaneVisible(FALLBACK_PANE_ID)
}

function open3DPane(ctx) {
  if (supportsOpenWorkspace()) {
    const close = sdk.host.openWorkspace(WORKSPACE_PANE_KEY, {
      title: '3D',
      surface: 'tool-panel',
      minWidth: '420px',
      render: () => jsx(ViewerPane, { ctx, paneId: WORKSPACE_PANE_ID }),
      onClose: () => {
        activeWorkspaceCloser = null
        if ($paneOpen && typeof $paneOpen.set === 'function') $paneOpen.set(false)
        if (!disposingPlugin) {
          try {
            ctx.storage?.set?.(STORAGE_OPEN_KEY, false)
          } catch (_err) {
            // Storage is best-effort.
          }
        }
      }
    })
    activeWorkspaceCloser = typeof close === 'function' ? close : null
    if ($paneOpen && typeof $paneOpen.set === 'function') $paneOpen.set(true)
    try {
      ctx.storage?.set?.(STORAGE_OPEN_KEY, true)
    } catch (_err) {
      // Storage is best-effort.
    }
    return
  }
  try {
    if (sdk.host && typeof sdk.host.undismissPane === 'function') {
      sdk.host.undismissPane(FALLBACK_PANE_ID)
    }
    if (sdk.host && typeof sdk.host.revealPane === 'function') {
      sdk.host.revealPane(FALLBACK_PANE_ID)
    }
  } catch (_err) {
    // Feature-detected for older desktop builds.
  }
}

function close3DPane() {
  if (typeof activeWorkspaceCloser === 'function') {
    const close = activeWorkspaceCloser
    activeWorkspaceCloser = null
    close()
  }
}

function toggle3DPane(ctx) {
  if (supportsOpenWorkspace()) {
    if (activeWorkspaceCloser && isPaneVisible(WORKSPACE_PANE_ID)) {
      close3DPane()
      return
    }
    open3DPane(ctx)
    return
  }
  if (isPaneVisible(FALLBACK_PANE_ID)) {
    if (ctx && typeof ctx.runAction === 'function') {
      ctx.runAction('view.toggleRightSidebar')
    }
    return
  }
  open3DPane(ctx)
}

function Toggle3DStatusButton({ ctx }) {
  const visible = usePaneVisibility(activePaneId())
  const openState =
    typeof sdk.useValue === 'function' && $paneOpen ? sdk.useValue($paneOpen) : false
  const active = supportsOpenWorkspace() ? Boolean(openState && visible) : Boolean(visible)
  return jsx('button', {
    type: 'button',
    onClick: () => toggle3DPane(ctx),
    title: 'Toggle 3D Viewer (Ctrl+Alt+D)',
    'aria-pressed': active,
    style: {
      border: active
        ? '1px solid var(--ui-accent, var(--dt-primary, var(--accent, Highlight)))'
        : '1px solid transparent',
      borderRadius: '4px',
      padding: '0 6px',
      height: '18px',
      lineHeight: '16px',
      fontSize: '11px',
      fontWeight: active ? 600 : 500,
      color: active
        ? 'var(--ui-accent, var(--dt-primary, var(--accent, Highlight)))'
        : 'var(--ui-text-secondary, var(--dt-muted-foreground, var(--muted-foreground, GrayText)))',
      background: 'transparent',
      cursor: 'pointer',
      whiteSpace: 'nowrap'
    },
    children: '3D'
  })
}

function ViewerBridge({
  ctx,
  design,
  paneId = FALLBACK_PANE_ID,
  compact = false,
  respectPaneVisibility = false,
  sessionId = null,
  reloadSignal = 0,
  defaultPrinter = '',
  onStatus,
  onDirty,
  onRefreshDesigns,
  onPrinterProfile,
  onSelectDesign
}) {
  const frameRef = useRef(null)
  const probeRef = useRef(null)
  const readyRef = useRef(false)
  const onMessageRef = useRef(null)
  const designRef = useRef(design || null)
  const dirtyRef = useRef({ dirty: false, changed: [], sourceDirty: false })
  const baselineRef = useRef(null)
  const pendingSignatureRef = useRef(null)
  const pollInFlightRef = useRef(false)
  const ownMutationCountRef = useRef(0)
  const lastReloadSignalRef = useRef(reloadSignal)
  const themeFrameRef = useRef(null)
  const theme = useTheme()
  const resolvedMode = theme?.renderedMode || theme?.resolvedMode || theme?.mode || 'dark'
  const themeName = theme?.themeName || ''
  const themeColors = theme?.theme?.colors || null
  const resolvedModeRef = useRef(resolvedMode)
  const themeColorsRef = useRef(themeColors)
  const defaultPrinterRef = useRef(typeof defaultPrinter === 'string' ? defaultPrinter : '')
  const [updateNotice, setUpdateNotice] = useState(false)
  const paneVisible = usePaneVisibility(paneId)
  const bundleQuery = useViewerBundle(ctx)

  designRef.current = design || null
  resolvedModeRef.current = resolvedMode
  themeColorsRef.current = themeColors
  defaultPrinterRef.current = typeof defaultPrinter === 'string' ? defaultPrinter : ''

  const dataUrl = useMemo(() => {
    const html = bundleQuery.data?.html
    if (typeof html !== 'string' || !html) return null
    return htmlToDataUrl(html)
  }, [bundleQuery.data])

  const postToFrame = useCallback(message => {
    const win = frameRef.current?.contentWindow
    if (!win) return
    win.postMessage(message, '*')
  }, [])

  const postTheme = useCallback(() => {
    let mode = resolvedModeRef.current
    try {
      const attr = document.documentElement.getAttribute('data-hermes-mode')
      if (attr === 'light' || attr === 'dark') mode = attr
    } catch (_err) {
      // Keep the resolved mode when the root attribute is unavailable.
    }
    postToFrame({
      source: '3d-studio-host',
      type: 'theme',
      mode,
      vars: readThemeVars(probeRef.current, themeColorsRef.current)
    })
  }, [postToFrame])

  const scheduleThemePost = useCallback(() => {
    if (typeof requestAnimationFrame !== 'function') {
      postTheme()
      return
    }
    if (themeFrameRef.current !== null && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(themeFrameRef.current)
    }
    themeFrameRef.current = requestAnimationFrame(() => {
      themeFrameRef.current = null
      postTheme()
    })
  }, [postTheme])

  const postDesign = useCallback(
    name => {
      if (!name) return
      postToFrame({
        source: '3d-studio-host',
        type: 'design',
        design: name,
        compact: compact === true,
        defaultPrinter: defaultPrinterRef.current
      })
    },
    [compact, postToFrame]
  )

  const postConfig = useCallback(() => {
    postToFrame({
      source: '3d-studio-host',
      type: 'config',
      defaultPrinter: defaultPrinterRef.current
    })
  }, [postToFrame])

  const postLayoutMode = useCallback(() => {
    postToFrame({
      source: '3d-studio-host',
      type: 'layout-mode',
      mode: readStoredLayoutMode(ctx)
    })
  }, [ctx, postToFrame])

  const readMetaSignature = useCallback(
    async name => {
      const meta = await ctx.rest(`/model/${encodeName(name)}/meta`, { timeoutMs: 30000 })
      return `${(meta && meta.etag) || ''}|${(meta && meta.mtime_ms) || 0}|${(meta && meta.scad_mtime_ms) || 0}`
    },
    [ctx]
  )

  const seedBaseline = useCallback(
    async name => {
      const target = typeof name === 'string' && name ? name : designRef.current
      if (!target) {
        baselineRef.current = null
        return
      }
      try {
        const signature = await readMetaSignature(target)
        if (designRef.current === target) {
          baselineRef.current = signature
          pendingSignatureRef.current = null
          setUpdateNotice(false)
        }
      } catch (_err) {
        // Transient meta read errors are retried on the next poll.
      }
    },
    [readMetaSignature]
  )

  const pollMeta = useCallback(async () => {
    const name = designRef.current
    if (!name || pollInFlightRef.current || ownMutationCountRef.current > 0) return
    if (respectPaneVisibility && typeof sdk.useValue === 'function' && paneVisible === false) return
    pollInFlightRef.current = true
    try {
      const signature = await readMetaSignature(name)
      if (designRef.current !== name || ownMutationCountRef.current > 0) return
      if (baselineRef.current === null) {
        baselineRef.current = signature
        return
      }
      if (signature === baselineRef.current) return
      if (!dirtyRef.current.dirty) {
        baselineRef.current = signature
        pendingSignatureRef.current = null
        setUpdateNotice(false)
        try {
          if (onRefreshDesigns) await onRefreshDesigns()
        } catch (_err) {
          // Refreshing the design list is best-effort.
        }
        if (designRef.current === name) {
          postToFrame({ source: '3d-studio-host', type: 'reload', design: name })
        }
      } else {
        pendingSignatureRef.current = signature
        setUpdateNotice(true)
      }
    } catch (_err) {
      // Ignore transient polling errors; the next tick retries.
    } finally {
      pollInFlightRef.current = false
    }
  }, [onRefreshDesigns, paneVisible, postToFrame, readMetaSignature, respectPaneVisibility])

  onMessageRef.current = event => {
    const frameWindow = frameRef.current?.contentWindow
    if (!frameWindow || event.source !== frameWindow) return
    const data = event.data
    if (!data || typeof data !== 'object') return
    if (data.source !== '3d-studio-viewer') return

    if (data.type === 'ready') {
      readyRef.current = true
      scheduleThemePost()
      postConfig()
      postLayoutMode()
      if (designRef.current) postDesign(designRef.current)
      return
    }
    if (data.type === 'layout-mode-set') {
      storeLayoutMode(ctx, data.mode === 'above' ? 'above' : 'side')
      return
    }
    if (data.type === 'status') {
      if (onStatus) {
        onStatus(
          typeof data.status === 'string' ? data.status : 'idle',
          typeof data.message === 'string' ? data.message : ''
        )
      }
      return
    }
    if (data.type === 'dirty') {
      const info = {
        dirty: Boolean(data.dirty),
        changed: Array.isArray(data.changed) ? data.changed : [],
        sourceDirty: Boolean(data.sourceDirty)
      }
      dirtyRef.current = info
      if (onDirty) onDirty(info)
      return
    }
    if (data.type === 'printer-profile') {
      const printer = typeof data.printer === 'string' ? data.printer : ''
      if (PRINTER_PROFILE_IDS.has(printer)) {
        storePrinterProfile(ctx, printer)
        if (onPrinterProfile) onPrinterProfile(printer)
      }
      return
    }
    if (data.type === 'ask') {
      const block =
        typeof data.block === 'string' && data.block.trim()
          ? data.block
          : `[3D model tweak request]\ndesign: ${
              typeof data.design === 'string' && data.design ? data.design : 'unknown'
            }`
      insertComposerBlock(
        block,
        sessionId ?? null,
        'Added to chat composer',
        'Tweak request inserted — review and send it when ready.',
        'Focus a chat composer and click Ask Hermes again.'
      )
      return
    }
    if (data.type === 'slice-print') {
      const block = typeof data.block === 'string' ? data.block : ''
      if (!block.trim()) {
        host.notify({
          kind: 'error',
          title: 'Unable to add to composer',
          message: 'The slice request block was empty.'
        })
        return
      }
      insertComposerBlock(
        block,
        sessionId ?? null,
        'Added slice request to chat composer',
        'Slice & print request inserted — review and send it when ready.',
        'Focus a chat composer and click Slice & Print again.'
      )
      return
    }
    if (data.type === 'request') {
      const id = data.id
      const action = data.action
      const payload = data.payload && typeof data.payload === 'object' ? data.payload : {}
      const isMutation =
        action === 'save' ||
        action === 'save-source' ||
        action === 'copy-example' ||
        action === 'version-restore' ||
        action === 'note-patch' ||
        action === 'preset-save' ||
        action === 'preset-delete' ||
        action === 'design-import'
      const targetName =
        typeof payload.design === 'string' && payload.design
          ? payload.design
          : typeof payload.name === 'string' && payload.name
            ? payload.name
            : designRef.current
      ;(async () => {
        if (isMutation) ownMutationCountRef.current += 1
        try {
          let result
          if (action === 'copy-example') {
            const name =
              typeof payload.name === 'string'
                ? payload.name
                : typeof payload.design === 'string'
                  ? payload.design
                  : ''
            result = await ctx.rest(`/examples/${encodeName(name)}/copy`, {
              method: 'POST',
              timeoutMs: 30000
            })
            if (onRefreshDesigns) {
              try {
                await onRefreshDesigns()
              } catch (_err) {
                // best-effort design list refresh
              }
            }
            host.notify({
              kind: 'success',
              title: 'Copied example',
              message: `Copied '${name}' into your workspace.`
            })
          } else {
            const call = buildRestCall(action, payload)
            result = await ctx.rest(call.path, call.opts)
          }
          if (isMutation) {
            await seedBaseline(targetName)
          }
          if (action === 'version-restore' && onRefreshDesigns) {
            try {
              await onRefreshDesigns()
            } catch (_err) {
              // best-effort design list refresh
            }
          }
          if (action === 'design-import') {
            const importedName =
              result && typeof result.name === 'string' && result.name
                ? result.name
                : result && typeof result.design === 'string' && result.design
                  ? result.design
                  : typeof payload.name === 'string'
                    ? payload.name
                    : ''
            if (onRefreshDesigns) {
              try {
                await onRefreshDesigns()
              } catch (_err) {
                // best-effort design list refresh
              }
            }
            if (onSelectDesign && importedName) onSelectDesign(importedName)
            if (importedName) {
              host.notify({
                kind: 'success',
                title: 'Imported design',
                message: `Imported '${importedName}' into your workspace.`
              })
            }
          }
          postToFrame({ source: '3d-studio-host', type: 'response', id, ok: true, data: result })
        } catch (err) {
          const normalized = normalizeRestError(err)
          if (isMutation && normalized.body && normalized.body.scad_saved) {
            await seedBaseline(targetName)
            if (action === 'version-restore' && onRefreshDesigns) {
              try {
                await onRefreshDesigns()
              } catch (_refreshErr) {
                // best-effort design list refresh
              }
            }
          }
          postToFrame({
            source: '3d-studio-host',
            type: 'response',
            id,
            ok: false,
            error: normalized
          })
        } finally {
          if (isMutation) {
            ownMutationCountRef.current = Math.max(0, ownMutationCountRef.current - 1)
          }
        }
      })()
    }
  }

  useEffect(() => {
    return ctx.addEventListener(window, 'message', event => {
      if (onMessageRef.current) onMessageRef.current(event)
    })
  }, [ctx])

  useEffect(() => {
    readyRef.current = false
  }, [dataUrl])

  useEffect(() => {
    if (readyRef.current) postConfig()
  }, [defaultPrinter, postConfig])

  useEffect(() => {
    if (readyRef.current) scheduleThemePost()
  }, [themeName, resolvedMode, themeColors, scheduleThemePost])

  useEffect(() => {
    if (typeof MutationObserver !== 'function' || typeof document === 'undefined') {
      return undefined
    }
    const observer = new MutationObserver(() => {
      scheduleThemePost()
    })
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['class', 'style', 'data-hermes-mode', 'data-hermes-theme']
    })
    return () => {
      observer.disconnect()
      if (themeFrameRef.current !== null && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(themeFrameRef.current)
        themeFrameRef.current = null
      }
    }
  }, [scheduleThemePost])

  useEffect(() => {
    designRef.current = design || null
    baselineRef.current = null
    pendingSignatureRef.current = null
    setUpdateNotice(false)
    dirtyRef.current = { dirty: false, changed: [], sourceDirty: false }
    if (onDirty) onDirty(dirtyRef.current)
    if (design) {
      seedBaseline(design)
      if (readyRef.current) postDesign(design)
    }
  }, [design, onDirty, postDesign, seedBaseline])

  useEffect(() => {
    if (!design) return undefined
    const dispose = ctx.setInterval(() => {
      pollMeta()
    }, POLL_INTERVAL_MS)
    return typeof dispose === 'function' ? dispose : undefined
  }, [ctx, design, pollMeta])

  useEffect(() => {
    if (lastReloadSignalRef.current === reloadSignal) return
    lastReloadSignalRef.current = reloadSignal
    bundleQuery.refetch()
    const name = designRef.current
    if (!name) return
    seedBaseline(name)
    postToFrame({ source: '3d-studio-host', type: 'reload', design: name })
  }, [bundleQuery.refetch, postToFrame, reloadSignal, seedBaseline])

  const handleReloadFromDisk = useCallback(() => {
    const name = designRef.current
    if (pendingSignatureRef.current) baselineRef.current = pendingSignatureRef.current
    pendingSignatureRef.current = null
    setUpdateNotice(false)
    if (!name) return
    if (onRefreshDesigns) {
      try {
        onRefreshDesigns()
      } catch (_err) {
        // best-effort design list refresh
      }
    }
    postToFrame({ source: '3d-studio-host', type: 'reload', design: name })
    seedBaseline(name)
  }, [onRefreshDesigns, postToFrame, seedBaseline])

  const handleDismissUpdate = useCallback(() => {
    if (pendingSignatureRef.current) baselineRef.current = pendingSignatureRef.current
    pendingSignatureRef.current = null
    setUpdateNotice(false)
  }, [])

  if (bundleQuery.isLoading) {
    return jsx('div', {
      className: 'flex h-full items-center justify-center p-4 text-sm',
      style: { color: 'var(--ui-text-secondary, var(--muted-foreground, GrayText))' },
      children: 'Loading 3D viewer…'
    })
  }

  if (bundleQuery.error || !dataUrl) {
    return jsx(BackendUnavailable, { onRetry: () => bundleQuery.refetch() })
  }

  const notice = updateNotice
    ? jsxs('div', {
        key: 'update-notice',
        className: 'flex items-center gap-1.5 px-2 py-1 text-xs',
        style: {
          borderBottom: '1px solid var(--ui-stroke-secondary, var(--border, GrayText))',
          color: 'var(--ui-text-primary, var(--foreground, CanvasText))',
          background:
            'color-mix(in srgb, var(--ui-accent, var(--accent, Highlight)) 12%, transparent)'
        },
        children: [
          jsx('span', { style: { marginRight: 'auto' }, children: 'Updated on disk —' }),
          jsx('button', {
            type: 'button',
            onClick: handleReloadFromDisk,
            style: buttonStyle,
            children: 'Reload'
          }),
          jsx('button', {
            type: 'button',
            onClick: handleDismissUpdate,
            style: buttonStyle,
            children: 'Dismiss'
          })
        ]
      })
    : null

  return jsxs('div', {
    className: 'flex h-full min-h-0 flex-col',
    style: { position: 'relative', minHeight: 0 },
    children: [
      jsx('span', {
        key: 'theme-probe',
        ref: probeRef,
        'aria-hidden': 'true',
        style: {
          position: 'absolute',
          width: 0,
          height: 0,
          overflow: 'hidden',
          pointerEvents: 'none'
        }
      }),
      notice,
      jsx('div', {
        key: 'frame',
        className: 'min-h-0 flex-1',
        style: { minHeight: 0 },
        children: jsx(SandboxedFrame, {
          ref: frameRef,
          src: dataUrl,
          title: compact ? '3D model preview' : '3D model',
          sandbox: 'allow-scripts allow-downloads',
          className: 'size-full border-0'
        })
      })
    ]
  })
}

function ViewerPane({ ctx, paneId = FALLBACK_PANE_ID }) {
  const [selectedDesign, setSelectedDesign] = useState(null)
  const [copying, setCopying] = useState(false)
  const [reloadSignal, setReloadSignal] = useState(0)
  const [viewerStatus, setViewerStatus] = useState({ status: 'idle', message: '' })
  const [dirtyInfo, setDirtyInfo] = useState({ dirty: false, changed: [], sourceDirty: false })
  const [printerOverride, setPrinterOverride] = useState(() => readStoredPrinterProfile(ctx))
  const paneSelectedDesign = usePaneSelectedDesign()

  const bundleQuery = useViewerBundle(ctx)

  const designsQuery = useQuery({
    queryKey: [PLUGIN_ID, 'designs'],
    queryFn: () => ctx.rest('/designs', { timeoutMs: 30000 }),
    staleTime: 5000,
    retry: false
  })

  const designs = Array.isArray(designsQuery.data?.designs) ? designsQuery.data.designs : []
  const selectedInfo = designs.find(item => item.name === selectedDesign) || null
  const serverDefaultPrinter =
    typeof designsQuery.data?.default_printer === 'string' ? designsQuery.data.default_printer : ''
  const defaultPrinter = printerOverride || serverDefaultPrinter

  const refreshDesigns = useCallback(() => designsQuery.refetch(), [designsQuery.refetch])

  const handlePrinterProfile = useCallback(
    printer => {
      if (typeof printer !== 'string' || !PRINTER_PROFILE_IDS.has(printer)) return
      storePrinterProfile(ctx, printer)
      setPrinterOverride(printer)
    },
    [ctx]
  )

  const handleViewerStatus = useCallback((status, message) => {
    setViewerStatus({ status: status || 'idle', message: message || '' })
  }, [])

  const handleViewerDirty = useCallback(info => {
    setDirtyInfo({
      dirty: Boolean(info && info.dirty),
      changed: info && Array.isArray(info.changed) ? info.changed : [],
      sourceDirty: Boolean(info && info.sourceDirty)
    })
  }, [])

  const copyExample = useCallback(
    async name => {
      const result = await ctx.rest(`/examples/${encodeName(name)}/copy`, {
        method: 'POST',
        timeoutMs: 30000
      })
      await designsQuery.refetch()
      setSelectedDesign(name)
      host.notify({
        kind: 'success',
        title: 'Copied example',
        message: `Copied '${name}' into your workspace.`
      })
      return result
    },
    [ctx, designsQuery.refetch]
  )

  useEffect(() => {
    if (typeof paneSelectedDesign !== 'string' || !paneSelectedDesign) return
    setSelectedDesign(paneSelectedDesign)
    setPaneSelectedDesign(null)
  }, [paneSelectedDesign])

  useEffect(() => {
    if (selectedDesign) return
    if (designs.length > 0 && !paneSelectedDesign) {
      setSelectedDesign(designs[0].name)
    }
  }, [designs, selectedDesign, paneSelectedDesign])

  useEffect(() => {
    if (bundleQuery.error || designsQuery.error) {
      setViewerStatus({ status: 'error', message: 'Backend unavailable' })
    }
  }, [bundleQuery.error, designsQuery.error])

  const handleRetry = useCallback(() => {
    bundleQuery.refetch()
    designsQuery.refetch()
  }, [bundleQuery.refetch, designsQuery.refetch])

  const handleCopy = useCallback(async () => {
    if (!selectedDesign || copying) return
    setCopying(true)
    try {
      await copyExample(selectedDesign)
      // setSelectedDesign(name) is a no-op when the bundled example is already
      // selected, so explicitly reload the frame to pick up write permissions.
      setReloadSignal(value => value + 1)
    } catch (err) {
      const normalized = normalizeRestError(err)
      host.notify({ kind: 'error', title: 'Copy failed', message: normalized.message })
    } finally {
      setCopying(false)
    }
  }, [copyExample, copying, selectedDesign])

  const handleReload = useCallback(() => {
    if (!selectedDesign) return
    designsQuery.refetch()
    setReloadSignal(value => value + 1)
  }, [designsQuery.refetch, selectedDesign])

  if (bundleQuery.isLoading) {
    return jsx('div', {
      className: 'flex h-full items-center justify-center p-4 text-sm',
      style: { color: 'var(--ui-text-secondary, var(--muted-foreground, GrayText))' },
      children: 'Loading 3D viewer…'
    })
  }

  if (bundleQuery.error || designsQuery.error || !bundleQuery.data?.html) {
    return jsx(BackendUnavailable, { onRetry: handleRetry })
  }

  const statusLabel =
    viewerStatus.status === 'loading'
      ? 'Loading…'
      : viewerStatus.status === 'rendering'
        ? 'Rendering…'
        : viewerStatus.status === 'saving'
          ? 'Saving…'
          : viewerStatus.status === 'queued'
            ? 'Queued…'
            : viewerStatus.status === 'error'
              ? viewerStatus.message || 'Error'
              : viewerStatus.status === 'ready'
                ? 'Ready'
                : 'Idle'
  const dirtyLabel = dirtyInfo.changed.length
    ? `modified (${dirtyInfo.changed.length})`
    : dirtyInfo.sourceDirty
      ? 'modified source'
      : 'modified'

  return jsxs('div', {
    className: 'flex h-full min-h-0 flex-col',
    style: { background: 'var(--ui-editor-surface-background, var(--ui-bg-chrome, var(--dt-background, var(--background, Canvas))))', minHeight: 0 },
    children: [
      jsxs('div', {
        className: 'flex flex-wrap items-center gap-1.5 px-2 py-1.5',
        style: {
          borderBottom: '1px solid var(--ui-stroke-secondary, var(--border, GrayText))',
          color: 'var(--ui-text-primary, var(--foreground, CanvasText))'
        },
        children: [
          jsx('select', {
            'aria-label': 'Select design',
            value: selectedDesign || '',
            disabled: designs.length === 0,
            onChange: event => setSelectedDesign(event.target.value || null),
            style: {
              flex: '1 1 130px',
              minWidth: '110px',
              maxWidth: '220px',
              padding: '2px 4px',
              borderRadius: '6px',
              border: '1px solid var(--ui-stroke-secondary, var(--border, GrayText))',
              color: 'var(--ui-text-primary, var(--foreground, CanvasText))',
              background: 'var(--ui-bg-card, var(--ui-bg-editor, var(--dt-card, var(--card, Canvas))))'
            },
            children: designs.length
              ? designs.map(item =>
                  jsx(
                    'option',
                    {
                      value: item.name,
                      children: item.readonly ? `${item.name} (bundled)` : item.name
                    },
                    item.name
                  )
                )
              : jsx('option', { value: '', children: 'No designs' })
          }),
          selectedInfo && selectedInfo.readonly
            ? jsx('span', { style: badgeStyle, children: 'read-only' })
            : null,
          selectedInfo && selectedInfo.readonly
            ? jsx('button', {
                type: 'button',
                onClick: handleCopy,
                disabled: copying,
                style: { ...buttonStyle, opacity: copying ? 0.5 : 1 },
                children: copying ? 'Copying…' : 'Copy to workspace'
              })
            : null,
          jsx('button', {
            type: 'button',
            onClick: handleReload,
            disabled: !selectedDesign,
            style: buttonStyle,
            children: 'Reload'
          })
        ]
      }),
      jsxs('div', {
        className: 'flex items-center gap-1.5 px-2 py-1',
        style: {
          borderBottom: '1px solid var(--ui-stroke-secondary, var(--border, GrayText))',
          color: 'var(--ui-text-secondary, var(--muted-foreground, GrayText))'
        },
        children: [
          jsx('span', {
            style: {
              ...badgeStyle,
              color:
                viewerStatus.status === 'error'
                  ? 'var(--dt-destructive, var(--ui-red, var(--destructive, Mark)))'
                  : 'var(--ui-text-secondary, var(--muted-foreground, GrayText))',
              borderColor:
                viewerStatus.status === 'error'
                  ? 'var(--dt-destructive, var(--ui-red, var(--destructive, Mark)))'
                  : 'var(--ui-stroke-secondary, var(--border, GrayText))'
            },
            title: statusLabel,
            children: statusLabel
          }),
          dirtyInfo.dirty
            ? jsx('span', {
                style: {
                  ...badgeStyle,
                  borderColor: 'var(--ui-accent, var(--accent, Highlight))',
                  color: 'var(--ui-accent, var(--accent, Highlight))'
                },
                children: dirtyLabel
              })
            : null
        ]
      }),
      jsx('div', {
        className: 'min-h-0 flex-1',
        style: { minHeight: 0 },
        children: jsx(ViewerBridge, {
          ctx,
          design: selectedDesign,
          paneId,
          compact: false,
          respectPaneVisibility: true,
          sessionId: null,
          reloadSignal,
          defaultPrinter,
          onStatus: handleViewerStatus,
          onDirty: handleViewerDirty,
          onRefreshDesigns: refreshDesigns,
          onPrinterProfile: handlePrinterProfile,
          onSelectDesign: setSelectedDesign
        })
      })
    ]
  })
}

function Model3dDirectiveCard({ ctx, attrs, sessionId }) {
  const design = attrs && typeof attrs.design === 'string' ? attrs.design : ''
  const designsQuery = useQuery({
    queryKey: [PLUGIN_ID, 'designs'],
    queryFn: () => ctx.rest('/designs', { timeoutMs: 30000 }),
    staleTime: 5000,
    retry: false
  })
  if (!design || design.includes('..') || !DESIGN_ATTR_RE.test(design)) return null
  const targetSessionId = sessionId !== undefined ? sessionId : null
  const serverDefaultPrinter =
    typeof designsQuery.data?.default_printer === 'string' ? designsQuery.data.default_printer : ''
  const defaultPrinter = readStoredPrinterProfile(ctx) || serverDefaultPrinter

  const openInPane = () => {
    setPaneSelectedDesign(design)
    open3DPane(ctx)
  }

  return jsxs('div', {
    className: 'flex flex-col overflow-hidden rounded-lg border',
    style: {
      height: '340px',
      borderColor: 'var(--ui-stroke-secondary, var(--border, GrayText))',
      background: 'var(--ui-editor-surface-background, var(--ui-bg-chrome, var(--dt-background, var(--background, Canvas))))',
      color: 'var(--ui-text-primary, var(--foreground, CanvasText))'
    },
    children: [
      jsxs('div', {
        className: 'flex items-center gap-2 px-2 py-1.5 text-xs',
        style: {
          borderBottom: '1px solid var(--ui-stroke-secondary, var(--border, GrayText))'
        },
        children: [
          jsx('span', { style: { fontWeight: 600, marginRight: 'auto' }, children: design }),
          jsx('button', {
            type: 'button',
            onClick: openInPane,
            style: buttonStyle,
            children: 'Open in 3D pane'
          })
        ]
      }),
      jsx('div', {
        className: 'min-h-0 flex-1',
        style: { minHeight: 0 },
        children: jsx(ViewerBridge, {
          ctx,
          design,
          compact: true,
          sessionId: targetSessionId,
          defaultPrinter,
          onPrinterProfile: printer => storePrinterProfile(ctx, printer)
        })
      })
    ]
  })
}

export default {
  id: PLUGIN_ID,
  name: '3D Studio',
  description:
    'Community interactive OpenSCAD 3D CAD viewer, parametric controls, and print-bed inspection inside Hermes Desktop.',
  register(ctx) {
    disposingPlugin = false
    activeWorkspaceCloser = null
    if (supportsOpenWorkspace()) {
      const shouldOpen = (() => {
        try {
          return ctx.storage?.get?.(STORAGE_OPEN_KEY, true) !== false
        } catch (_err) {
          return true
        }
      })()
      if (shouldOpen) {
        ctx.setTimeout(() => {
          if (!disposingPlugin) open3DPane(ctx)
        }, 0)
      }
      ctx.onDispose(() => {
        disposingPlugin = true
        close3DPane()
        if ($paneOpen && typeof $paneOpen.set === 'function') $paneOpen.set(false)
      })
    } else {
      ctx.register({
        id: 'viewer',
        area: PANES_AREA,
        title: '3D',
        data: { placement: 'right', width: '440px' },
        render: () => jsx(ViewerPane, { ctx, paneId: FALLBACK_PANE_ID })
      })
    }
    if (typeof sdk.TRANSCRIPT_DIRECTIVE_AREA === 'string') {
      ctx.register({
        id: 'model3d-directive',
        area: sdk.TRANSCRIPT_DIRECTIVE_AREA,
        data: {
          name: 'model3d',
          render: props => jsx(Model3dDirectiveCard, { ctx, ...props })
        }
      })
    }
    if (sdk.STATUSBAR_AREAS && typeof sdk.STATUSBAR_AREAS.right === 'string') {
      ctx.register({
        id: 'toggle-3d',
        area: sdk.STATUSBAR_AREAS.right,
        order: 70,
        render: () => jsx(Toggle3DStatusButton, { ctx })
      })
    }
    if (typeof sdk.PALETTE_AREA === 'string') {
      ctx.register({
        id: 'toggle-3d-palette',
        area: sdk.PALETTE_AREA,
        data: {
          id: '3d-studio.toggle3d',
          action: '3d-studio.toggle3d',
          label: 'Toggle 3D Viewer',
          keywords: ['3d', 'viewer', 'bambu', 'openscad', 'stl', 'cad', 'model'],
          detail: () => (isViewerPaneVisible() ? 'Shown' : 'Hidden'),
          detailVariant: 'state',
          run: () => toggle3DPane(ctx)
        }
      })
    }
    if (typeof sdk.KEYBINDS_AREA === 'string') {
      ctx.register({
        id: 'toggle-3d-keybind',
        area: sdk.KEYBINDS_AREA,
        data: {
          id: '3d-studio.toggle3d',
          category: 'view',
          defaults: ['mod+alt+d'],
          label: 'Toggle 3D Viewer',
          run: () => toggle3DPane(ctx)
        }
      })
    }
  }
}
