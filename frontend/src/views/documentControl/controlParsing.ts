import type { KnowledgeDocument } from '../../api/knowledge'
import { statusLabel } from '../knowledge/knowledgeUi'

const stages: Record<string, string> = {
  uploading: '保存原件中',
  uploaded: '等待解析',
  queued: '等待解析',
  configuring: '准备解析',
  parsing: '提取正文与建立索引',
  ready: '解析完成',
  failed: '解析失败',
}

const processing = new Set(['uploading', 'uploaded', 'queued', 'configuring', 'parsing'])

export function documentProcessing(status: string): boolean {
  return processing.has(status)
}

export function originalSaveFailed(document: KnowledgeDocument): boolean {
  return document.error_code === 'KNOWLEDGE_OBJECT_WRITE_FAILED'
}

export function parseStage(document: KnowledgeDocument): string {
  if (document.status === 'parsing') {
    if (document.progress >= 0.95) return '校验索引'
    if (document.progress >= 0.3) return '生成向量'
    if (document.progress >= 0.1) return '提取图文与分块'
    return '读取原件'
  }
  return originalSaveFailed(document) ? '原件保存失败' : (stages[document.status] ?? statusLabel(document.status))
}
