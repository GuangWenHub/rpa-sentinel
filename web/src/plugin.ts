// Injected at build time from the audited extension file list. No runtime fetch or install.
declare const __SENTINEL_PLUGIN__: { name: string; version: string; archive: string; filename: string }
const bundle = __SENTINEL_PLUGIN__
export const pluginVersion = bundle.version
export const pluginName = bundle.name
export function downloadPlugin() {
  const bytes = Uint8Array.from(atob(bundle.archive), (c) => c.charCodeAt(0))
  const link = document.createElement('a')
  const url = URL.createObjectURL(new Blob([bytes], { type: 'application/zip' }))
  link.href = url
  link.download = bundle.filename
  document.body.appendChild(link)
  try {
    link.click()
  } finally {
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 30000)
  }
}
