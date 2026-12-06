<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, useId } from 'vue'
import type { OfficeConfiguration } from '../../api/knowledgeEditing'

interface OfficeInstance {
  destroyEditor(): void
  setRequestedDocument?: (request: Record<string, unknown>) => void
}

interface OfficeApi {
  DocEditor: new (target: string, config: Record<string, unknown>) => OfficeInstance
}

const props = defineProps<{ configuration: OfficeConfiguration; comparison?: Record<string, unknown> }>()
const emit = defineEmits<{ ready: []; dirty: [value: boolean]; error: [message: string] }>()
const target = useId()
const loading = ref(true)
const viewport = ref<HTMLElement>()
let editor: OfficeInstance | undefined
let alive = true

function serviceUrl(): URL {
  const url = new URL(props.configuration.editor_url, window.location.origin)
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('编辑服务地址不正确。')
  }
  return url
}

function loadApi(url: URL): Promise<OfficeApi> {
  const scope = window as Window & { DocsAPI?: OfficeApi }
  const source = url.href.replace(/\/$/, '') + '/web-apps/apps/api/documents/api.js'
  const current = Array.from(document.scripts).find(script => script.src === source)
  if (current?.dataset.loaded && scope.DocsAPI?.DocEditor) return Promise.resolve(scope.DocsAPI)
  return new Promise((resolve, reject) => {
    const script = current ?? document.createElement('script')
    const timer = window.setTimeout(() => {
      script.remove()
      reject(new Error('编辑服务连接超时。'))
    }, 15_000)
    script.addEventListener('load', () => {
      window.clearTimeout(timer)
      if (!scope.DocsAPI?.DocEditor) {
        script.remove()
        reject(new Error('编辑服务初始化失败。'))
        return
      }
      script.dataset.loaded = 'true'
      resolve(scope.DocsAPI)
    }, { once: true })
    script.addEventListener('error', () => {
      window.clearTimeout(timer)
      script.remove()
      reject(new Error('无法加载在线编辑器。'))
    }, { once: true })
    if (!current) {
      script.src = source
      script.referrerPolicy = 'no-referrer'
      document.head.append(script)
    }
  })
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function isWritable(config: Record<string, unknown>): boolean {
  return !props.comparison && record(config.editorConfig) && config.editorConfig.mode === 'edit'
    && record(config.document) && record(config.document.permissions) && config.document.permissions.edit === true
}

function delegateClipboard(frame: HTMLIFrameElement, origin: string): void {
  const src = frame.getAttribute('src')
  if (!src || !URL.canParse(src, window.location.href)) return
  const url = new URL(src, window.location.href)
  if (!['https:', 'http:'].includes(url.protocol) || url.origin !== origin || url.username || url.password) return
  const existing = (frame.getAttribute('allow') ?? '').split(';').map(value => value.trim()).filter(Boolean)
  const directives = existing.filter(value => !/^clipboard-(read|write)(\s|$)/i.test(value))
  directives.push(`clipboard-read ${origin}`, `clipboard-write ${origin}`)
  frame.setAttribute('allow', directives.join('; '))
}

function createEditor(api: OfficeApi, config: Record<string, unknown>, origin: string): OfficeInstance {
  const host = viewport.value
  const placeholder = document.getElementById(target)
  if (!host || !placeholder || placeholder.parentNode !== host || !isWritable(config)) {
    return new api.DocEditor(target, config)
  }

  // SDK 同步替换占位节点。剪贴板容器策略必须在 iframe 导航前写入，构造后补写不会作用于本次导航。
  const ownMethod = Object.getOwnPropertyDescriptor(host, 'replaceChild')
  const replace = host.replaceChild
  host.replaceChild = function replaceOfficeFrame<T extends Node>(node: Node, child: T): T {
    if (Object.is(child, placeholder) && node instanceof HTMLIFrameElement) delegateClipboard(node, origin)
    return replace.call(this, node, child) as T
  }
  try {
    return new api.DocEditor(target, config)
  } finally {
    if (ownMethod) Object.defineProperty(host, 'replaceChild', ownMethod)
    else Reflect.deleteProperty(host, 'replaceChild')
  }
}

async function open(): Promise<void> {
  try {
    const url = serviceUrl()
    const api = await loadApi(url)
    if (!alive) return
    editor = createEditor(api, {
      ...props.configuration.config,
      width: '100%',
      height: '100%',
      events: {
        onAppReady: () => { loading.value = false },
        onDocumentReady: () => {
          if (!alive) return
          loading.value = false
          if (props.comparison) {
            if (editor?.setRequestedDocument) editor.setRequestedDocument(props.comparison)
            else emit('error', '当前编辑服务无法加载只读红线，您仍可使用原文对照。')
          }
          emit('ready')
        },
        onDocumentStateChange: (event: { data: unknown }) => {
          // false 表示改动已发送给编辑服务，最终持久化仍由平台回调确认。
          if (alive && typeof event.data === 'boolean') emit('dirty', event.data)
        },
        onError: () => {
          if (alive) {
            loading.value = false
            emit('error', '编辑器报告异常，请核对保存状态后重新打开。')
          }
        },
      },
    }, url.origin)
  } catch (value) {
    if (alive) {
      loading.value = false
      emit('error', value instanceof Error ? value.message : '暂时无法打开在线编辑器。')
    }
  }
}

onMounted(() => { void open() })
onBeforeUnmount(() => { alive = false; editor?.destroyEditor() })
</script>

<template>
  <div
    ref="viewport"
    class="office-editor"
    :aria-busy="loading"
  >
    <p
      v-if="loading"
      role="status"
    >
      正在连接文档编辑服务…
    </p>
    <div
      :id="target"
      class="office-editor__frame"
    />
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.office-editor {
  min-width: 0;
  min-height: 480px;
  display: flex;
  flex-direction: column;
  border: 1px solid $line;
  border-radius: $control-radius;
  background: $paper;
  overflow: hidden;

  &__frame, :deep(iframe) { width: 100%; height: clamp(480px, 67dvh, 920px); border: 0; }
  p { margin: 10px 14px; color: $muted; }
}
</style>
