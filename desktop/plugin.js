import { PANES_AREA, SandboxedFrame, host, useQuery, useTheme } from '@hermes/plugin-sdk'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const PLUGIN_ID = 'bambu-lab'

const THEME_VARS = [
  '--ui-text-primary',
  '--ui-text-secondary',
  '--ui-text-tertiary',
  '--ui-accent',
  '--ui-stroke-secondary',
  '--card',
  '--background',
  '--destructive',
  '--foreground',
  '--muted-foreground',
  '--accent',
  '--border'
]

function readThemeVars() {
  const styles = getComputedStyle(document.documentElement)
  const vars = {}
  for (const name of THEME_VARS) {
    const value = styles.getPropertyValue(name).trim()
    if (value) vars[name] = value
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

function BackendUnavailable({ onRetry }) {
  return jsxs('div', {
    className: 'flex h-full flex-col items-center justify-center gap-2 p-6 text-center text-sm',
    style: {
      color: 'var(--ui-text-secondary, var(--muted-foreground, GrayText))',
      background: 'var(--background, Canvas)'
    },
    children: [
      jsx('div', {
        style: { color: 'var(--ui-text-primary, var(--foreground, CanvasText))', fontWeight: 600 },
        children: '3D backend unavailable'
      }),
      jsx('div', {
        children: 'Enable the bambu-lab plugin for this agent and make sure its dashboard backend is mounted on the gateway.'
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

function ViewerPane({ ctx }) {
  const frameRef = useRef(null)
  const readyRef = useRef(false)
  const theme = useTheme()
  const resolvedMode = theme?.resolvedMode || theme?.mode || 'dark'
  const themeName = theme?.themeName || ''
  const [error, setError] = useState(null)

  const bundleQuery = useQuery({
    queryKey: [PLUGIN_ID, 'viewer-bundle'],
    queryFn: () => ctx.rest('/viewer-bundle', { timeoutMs: 20000 }),
    staleTime: Infinity,
    retry: false
  })

  const dataUrl = useMemo(() => {
    const html = bundleQuery.data?.html
    if (typeof html !== 'string' || !html) return null
    return htmlToDataUrl(html)
  }, [bundleQuery.data])

  const postTheme = useCallback(() => {
    const win = frameRef.current?.contentWindow
    if (!win) return
    win.postMessage(
      {
        source: 'bambu-host',
        type: 'theme',
        mode: resolvedMode,
        vars: readThemeVars()
      },
      '*'
    )
  }, [resolvedMode])

  useEffect(() => {
    const handler = (event) => {
      const frameWindow = frameRef.current?.contentWindow
      if (!frameWindow || event.source !== frameWindow) return
      const data = event.data
      if (!data || typeof data !== 'object') return
      if (data.source !== 'bambu-viewer') return
      if (data.type === 'ready') {
        readyRef.current = true
        postTheme()
      }
    }
    return ctx.addEventListener(window, 'message', handler)
  }, [ctx, postTheme])

  useEffect(() => {
    if (bundleQuery.error) {
      setError('viewer_bundle_failed')
    } else {
      setError(null)
    }
  }, [bundleQuery.error])

  useEffect(() => {
    if (readyRef.current) postTheme()
  }, [themeName, resolvedMode, postTheme])

  useEffect(() => {
    readyRef.current = false
  }, [dataUrl])

  if (bundleQuery.isLoading) {
    return jsx('div', {
      className: 'flex h-full items-center justify-center p-4 text-sm',
      style: { color: 'var(--ui-text-secondary, var(--muted-foreground, GrayText))' },
      children: 'Loading 3D viewer…'
    })
  }

  if (bundleQuery.error || !dataUrl || error) {
    return jsx(BackendUnavailable, { onRetry: () => bundleQuery.refetch() })
  }

  return jsx('div', {
    className: 'flex h-full min-h-0 flex-col',
    style: { background: 'var(--background, Canvas)' },
    children: jsx(SandboxedFrame, {
      ref: frameRef,
      src: dataUrl,
      title: '3D model',
      className: 'size-full border-0'
    })
  })
}

export default {
  id: PLUGIN_ID,
  name: 'Bambu Lab 3D Viewer',
  description: 'Interactive OpenSCAD 3D model viewer and parameter controls inside Hermes Desktop.',
  register(ctx) {
    ctx.register({
      id: 'viewer',
      area: PANES_AREA,
      title: '3D',
      data: { placement: 'right', width: '440px' },
      render: () => jsx(ViewerPane, { ctx })
    })
  }
}
