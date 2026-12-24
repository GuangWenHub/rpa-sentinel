import { defineConfig } from 'vite'
import { viteSingleFile } from 'vite-plugin-singlefile'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'

// Always produce the portable package from the same checkout as the console.
// Never enumerate the extension directory: a local desktop.pub may sit next to these files.
const dir = fileURLToPath(new URL('../browser/yingdao-plan-read/', import.meta.url))
const pack = String.raw`
import base64, io, json, pathlib, sys, zipfile
base=pathlib.Path(sys.argv[1])
files=('manifest.json','background.js','manager.js','reader.js','popup.html','popup.js')
buf=io.BytesIO()
with zipfile.ZipFile(buf,'w') as archive:
    for name in files:
        p=base/name
        if p.is_symlink() or p.resolve().parent != base.resolve():
            raise ValueError(name)
        data=p.read_bytes()
        if name=='manifest.json':
            manifest=json.loads(data.decode('utf-8-sig'))
        archive.writestr(zipfile.ZipInfo(name),data,compress_type=zipfile.ZIP_DEFLATED)
print(json.dumps(dict(name=manifest['name'],version=manifest['version'],archive=base64.b64encode(buf.getvalue()).decode('ascii'))))
`
const bundle = JSON.parse(
  execFileSync(process.env.PYTHON || 'python', ['-I', '-c', pack, dir], {
    encoding: 'utf8',
    windowsHide: true,
  }),
)
const versionParts = typeof bundle.version === 'string' ? bundle.version.split('.') : []
if (
  !bundle.name?.trim() ||
  versionParts.length > 4 ||
  !versionParts.some((v) => Number(v) > 0) ||
  versionParts.some((v) => !/^(0|[1-9]\d{0,4})$/.test(v) || Number(v) > 65535)
)
  throw Error('请检查随附插件名称和版本号')
bundle.filename = 'sentinel-browser-' + bundle.version + '.zip'

function buildLabel() {
  try {
    const script = fileURLToPath(new URL('../scripts/delivery.py', import.meta.url))
    return JSON.parse(execFileSync(process.env.PYTHON || 'python', ['-B', '-I', '-S', script, 'inspect'], {
      encoding: 'utf8', windowsHide: true, timeout: 10000,
    })).build
  } catch {
    return '源码包 · 未核实提交'
  }
}

export default defineConfig(({ mode }) => ({
  define: {
    __SENTINEL_PLUGIN__: JSON.stringify(bundle),
    __SENTINEL_BUILD__: JSON.stringify(mode === 'live' ? buildLabel() : ''),
  },
  plugins: [
    {
      name: 'sentinel-select-entry',
      transformIndexHtml: {
        order: 'pre',
        handler: (html) =>
          mode === 'live'
            ? html.replace('./src/main.tsx', './src/live.tsx').replace('交互预览', '本机控制台')
            : html,
      },
    },
    viteSingleFile(),
    {
      name: 'sentinel-portable-plugin',
      writeBundle(options) {
        writeFileSync(join(options.dir, bundle.filename), Buffer.from(bundle.archive, 'base64'))
      },
    },
  ],
  build: { outDir: mode === 'live' ? 'dist/live' : 'dist', emptyOutDir: false, reportCompressedSize: true },
}))
