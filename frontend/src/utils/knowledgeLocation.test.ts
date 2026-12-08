import { expect, it } from 'vitest'
import { knowledgeLocation } from './knowledgeLocation'

it('视觉区域显示真实物理页和逻辑区域', () => {
  expect(knowledgeLocation([{ kind: 'pdf', page: 1, panel: 3, ocr: true, ocr_source: 'vision' }])).toEqual({
    label: '第 1 页 · 区域 3 · 视觉 OCR', page: 1,
  })
  expect(knowledgeLocation([{ kind: 'pdf', page: 2, ocr: true }]).label).toBe('第 2 页 · OCR')
})
