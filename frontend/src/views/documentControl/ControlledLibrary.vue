<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { ApiError } from '../../api/client'
import { canSubmitControlRevision, getLibraryWorkflow, revisionLabels, submitControlledVersion, type LibraryWorkflow, type RevisionStatus } from '../../api/documentControl'
import { getKnowledgeBase, getKnowledgeDocument, listKnowledgeDocuments, type KnowledgeBase, type KnowledgeDocument } from '../../api/knowledge'
import { createKnowledgeDraft, listKnowledgeDrafts, uploadKnowledgeDraft, type KnowledgeDraft } from '../../api/knowledgeEditing'
import type { LibraryCapability } from '../../api/knowledgePermissions'
import { useAuthStore } from '../../stores/auth'
import { progressLabel, statusLabel, timeLabel } from '../knowledge/knowledgeUi'
import DocumentReadersDialog from '../knowledge/DocumentReadersDialog.vue'
import { documentProcessing, parseStage } from './controlParsing'
import ControlDialog from './ControlDialog.vue'
import ControlDraftEditor from './ControlDraftEditor.vue'
import ControlLibraryAccess from './ControlLibraryAccess.vue'
import ControlQuestion from './ControlQuestion.vue'
import ControlRetrievalTest from './ControlRetrievalTest.vue'
import ControlReviewForm from './ControlReviewForm.vue'
import ControlUpload from './ControlUpload.vue'
import ControlVersion from './ControlVersion.vue'

const props = defineProps<{ kbId: string }>()
const auth = useAuthStore()
const kb = ref<KnowledgeBase>()
const documents = ref<KnowledgeDocument[]>([])
const working = ref<KnowledgeDocument[]>([])
const workflow = ref<LibraryWorkflow>()
const query = ref('')
const workflowTab = ref<'current' | 'working' | 'issues' | 'retrieval'>('current')
const loading = ref(false)
const error = ref('')
const notice = ref('')
const questionOpen = ref(false)
const selection = ref<{ id: string; page?: number }>()
const upload = ref<{ parent?: KnowledgeDocument }>()
const readersDocument = ref<KnowledgeDocument>()
const reviewDocumentId = ref<string>()
const reviewBusy = ref(false)
const reviewError = ref('')
const permissionsOpen = ref(false)
const drafts = ref<KnowledgeDraft[]>([])
const draftError = ref('')
const editorAvailable = ref(false)
const draftEditor = ref<KnowledgeDraft>()
const draftForm = ref(false)
const draftName = ref('')
const draftFormat = ref<'docx' | 'xlsx'>('docx')
const draftFile = ref<File>()
const draftBusy = ref(false)
const listRevisionLabels = { ...revisionLabels, 'ready-for-review': '待送审', 'needs-reassignment': '待改派' }
const revisions = computed(() => new Map(workflow.value?.revisions.map(item => [item.document_id, item])))
const allDocuments = computed(() => new Map([...documents.value, ...working.value].map(item => [item.id, item])))
const publishedVersionByRoot = computed(() => new Map(documents.value.map(item => [item.version_root_id ?? item.id, item.version_number ?? 1])))
const pendingDocuments = computed(() => working.value.filter(item => {
  const status = revisions.value.get(item.id)?.status
  const published = publishedVersionByRoot.value.get(item.version_root_id ?? item.id)
  return status && status !== 'released' && status !== 'superseded'
    && (!published || (item.version_number ?? 1) > published)
}))
const filtered = computed(() => {
  const search = query.value.trim().toLowerCase()
  const rows = workflowTab.value === 'working' ? pendingDocuments.value : documents.value
  return rows.filter(item => item.name.toLowerCase().includes(search))
})
const reviewTarget = computed(() => pendingDocuments.value.find(file => file.id === reviewDocumentId.value && canSubmitReview(file)))
const reassignReview = computed(() => revisions.value.get(reviewDocumentId.value ?? '')?.can_reassign === true)
const canContribute = computed(() => hasCapability('contribute'))
const canManage = computed(() => hasCapability('manage'))
const canPublish = computed(() => hasCapability('publish'))
const canSeeWorking = computed(() => canContribute.value || canManage.value || canPublish.value)
const reviewerCandidates = computed(() => {
  const candidates = workflow.value?.reviewers ?? workflow.value?.members ?? []
  const excluded = revisions.value.get(reviewDocumentId.value ?? '')?.ineligible_reviewer_ids ?? []
  return candidates.filter(item => item.user_id !== auth.session?.user.id && !excluded.includes(item.user_id))
})
const pollDelay = 5000
const detailBatchSize = 12
let alive = true
let loadStamp = 0
let timer: ReturnType<typeof setTimeout> | undefined

function hasCapability(action: LibraryCapability): boolean {
  return kb.value?.capabilities?.includes(action) ?? !!kb.value?.can_manage
}

async function load(quiet = false): Promise<void> {
  clearTimeout(timer)
  const stamp = ++loadStamp
  if (!quiet) {
    loading.value = true
    error.value = ''
  }
  const current = (): boolean => alive && stamp === loadStamp
  try {
    const library = await getKnowledgeBase(props.kbId)
    if (!current()) return
    if (!library.control_kind) throw new Error('所选知识库没有启用文控。')
    kb.value = library
    if ((workflowTab.value === 'working' && !canSeeWorking.value)
      || (workflowTab.value === 'issues' && !canPublish.value)
      || (workflowTab.value === 'retrieval' && !canManage.value)) switchTab('current')
    // 正式库能力由服务端返回，避免在仅有旧版权限字段时请求新的编辑端点。
    const draftsRequest = library.capabilities?.includes('contribute')
      ? listKnowledgeDrafts(props.kbId).then(data => ({ data, error: '' })).catch((value: unknown) => ({
        data: undefined,
        error: value instanceof Error ? value.message : '暂时无法读取在线工作稿。',
      })) : Promise.resolve({ data: undefined, error: '' })
    const [docs, flow, draftResult] = await Promise.all([
      listKnowledgeDocuments(props.kbId), getLibraryWorkflow(props.kbId),
      draftsRequest,
    ])
    if (!current()) return
    workflow.value = flow
    documents.value = docs
    drafts.value = draftResult.data?.items ?? []
    editorAvailable.value = draftResult.data?.editor_available ?? false
    draftError.value = draftResult.error
    const knownIds = new Set(docs.map(item => item.id))
    const neededIds = [...new Set([
      ...flow.revisions.filter(item => item.status !== 'released' && item.status !== 'superseded').map(item => item.document_id),
      ...flow.issues.map(item => item.document_id),
    ])].filter(id => !knownIds.has(id))
    const fetched: KnowledgeDocument[] = []
    let incomplete = false
    for (let offset = 0; offset < neededIds.length; offset += detailBatchSize) {
      const rows = await Promise.allSettled(neededIds.slice(offset, offset + detailBatchSize).map(getKnowledgeDocument))
      if (!current()) return
      for (const row of rows) {
        if (row.status === 'fulfilled') fetched.push(row.value)
        else incomplete = true
      }
    }
    working.value = fetched
    error.value = incomplete ? '部分版本资料暂时无法读取，请刷新重试。' : ''
  } catch (value) {
    if (current()) {
      error.value = value instanceof Error ? value.message : '无法读取受控库'
      if (value instanceof ApiError && [401, 403, 404].includes(value.status)) {
        kb.value = undefined
        documents.value = []
        working.value = []
        workflow.value = undefined
        drafts.value = []
        draftEditor.value = undefined
        selection.value = undefined
        editorAvailable.value = false
      }
    }
  } finally {
    if (current()) {
      loading.value = false
      if ([...documents.value, ...pendingDocuments.value].some(item => documentProcessing(item.status))) {
        timer = setTimeout(() => void load(true), pollDelay)
      }
    }
  }
}

function switchTab(tab: typeof workflowTab.value): void {
  workflowTab.value = tab
  query.value = ''
}

function uploaded(document: KnowledgeDocument): void {
  upload.value = undefined
  switchTab('working')
  notice.value = `V${document.version_number ?? 1} 已保存为草稿。`
  void load()
}

function workflowChanged(message: string): void {
  selection.value = undefined
  notice.value = message
  void load()
}

function openVersion(id: string, page?: number): void {
  selection.value = { id, page }
}

function canSubmitReview(file: KnowledgeDocument): boolean {
  const revision = revisions.value.get(file.id)
  return (revision?.can_submit ?? canContribute.value)
    && canSubmitControlRevision(file.status, revision?.status, revision?.can_reassign)
}

function listRevisionStatus(file: KnowledgeDocument): RevisionStatus | 'ready-for-review' | 'needs-reassignment' {
  const revision = revisions.value.get(file.id)
  const status = revision?.status ?? 'released'
  if (revision?.can_reassign && canSubmitReview(file)) return 'needs-reassignment'
  return status === 'draft' && canSubmitReview(file) ? 'ready-for-review' : status
}

function openReview(file: KnowledgeDocument): void {
  reviewError.value = ''
  reviewDocumentId.value = file.id
}

async function submitReview(reviewerId: string): Promise<void> {
  const file = reviewTarget.value
  if (!file || reviewBusy.value) return
  const reassigning = reassignReview.value
  reviewBusy.value = true
  reviewError.value = ''
  try {
    await submitControlledVersion(file.id, reviewerId)
    if (!alive) return
    reviewDocumentId.value = undefined
    notice.value = reassigning ? '已改派审批人。' : '已提交审批。'
    await load()
  } catch (value) {
    if (alive) reviewError.value = value instanceof Error ? value.message : '提交审批失败，请重试。'
  } finally {
    reviewBusy.value = false
  }
}

function readersSaved(): void {
  readersDocument.value = undefined
  notice.value = '已更新文件读取权限。'
  void load()
}

function startVersion(parent: KnowledgeDocument): void {
  selection.value = undefined
  upload.value = { parent }
}

async function startDraft(source?: KnowledgeDocument): Promise<void> {
  if (draftBusy.value || !canContribute.value || !editorAvailable.value) return
  const name = draftName.value.trim()
  if (!source && !name && !draftFile.value) return
  draftError.value = ''
  draftBusy.value = true
  try {
    const result = !source && draftFile.value
      ? await uploadKnowledgeDraft(props.kbId, draftFile.value)
      : await createKnowledgeDraft(props.kbId, source ? { source_document_id: source.id }
        : { name: `${name.replace(/\.(docx|xlsx)$/i, '')}.${draftFormat.value}` })
    if (!alive) return
    selection.value = undefined
    draftForm.value = false
    draftEditor.value = result
  } catch (value) {
    if (alive) draftError.value = value instanceof Error ? value.message : '无法创建在线工作稿。'
  } finally {
    if (alive) draftBusy.value = false
  }
}

function openDraftForm(): void {
  draftName.value = ''
  draftFormat.value = 'docx'
  draftFile.value = undefined
  draftError.value = ''
  draftForm.value = true
}

function closeDraft(): void {
  draftEditor.value = undefined
  switchTab('working')
  void load(true)
}

function draftFrozen(): void {
  notice.value = '已生成候选版本，解析完成后可在待处理版本中送审。'
  closeDraft()
}

function permissionsSaved(): void {
  permissionsOpen.value = false
  notice.value = '已保存成员与权限。'
  void load()
}

void load()
onBeforeUnmount(() => { alive = false; clearTimeout(timer) })
</script>

<template>
  <RouterLink
    class="document-control__back"
    :to="{ name: 'document-control' }"
  >← 返回受控文件库</RouterLink>
  <template v-if="kb">
    <header class="document-control__heading">
      <div>
        <p class="document-control__eyebrow">
          {{ kb.control_kind === 'project' ? '项目库' : '部门库' }} · {{ kb.control_owner }}
        </p>
        <h1>{{ kb.name }}</h1>
        <p v-if="kb.description">
          {{ kb.description }}
        </p>
      </div>
      <div class="document-control__actions">
        <button
          type="button"
          :disabled="kb.status !== 'ready'"
          @click="questionOpen = true"
        >
          在此库提问
        </button>
        <button
          v-if="canContribute"
          type="button"
          class="document-control__primary"
          :disabled="kb.status !== 'ready'"
          @click="upload = {}"
        >
          上传入库
        </button>
        <button
          v-if="canContribute && editorAvailable"
          type="button"
          :disabled="kb.status !== 'ready'"
          @click="openDraftForm"
        >
          新建在线文档
        </button>
        <button
          v-if="canManage"
          type="button"
          @click="permissionsOpen = true"
        >
          成员与权限
        </button>
      </div>
    </header>
    <p
      v-if="notice"
      class="document-control__notice"
      role="status"
    >
      {{ notice }}
    </p>
    <p
      v-if="kb.status !== 'ready'"
      class="document-control__empty"
    >
      知识库状态为{{ statusLabel(kb.status) }}。
    </p>
    <div class="document-control__toolbar">
      <div
        class="document-control__segments"
        aria-label="库内工作区"
      >
        <button
          type="button"
          :aria-pressed="workflowTab === 'current'"
          @click="switchTab('current')"
        >
          现行文件
        </button>
        <button
          v-if="canSeeWorking"
          type="button"
          :aria-pressed="workflowTab === 'working'"
          @click="switchTab('working')"
        >
          待处理版本 <span v-if="pendingDocuments.length + drafts.length">{{ pendingDocuments.length + drafts.length }}</span>
        </button>
        <button
          v-if="canPublish"
          type="button"
          :aria-pressed="workflowTab === 'issues'"
          @click="switchTab('issues')"
        >
          分发与签收
        </button>
        <button
          v-if="canManage"
          type="button"
          :aria-pressed="workflowTab === 'retrieval'"
          @click="switchTab('retrieval')"
        >
          检索测试
        </button>
      </div>
      <div
        v-if="workflowTab !== 'retrieval'"
        class="document-control__actions"
      >
        <input
          v-if="workflowTab !== 'issues'"
          v-model="query"
          type="search"
          aria-label="搜索文件名称"
          placeholder="搜索文件名称"
        />
        <button
          type="button"
          :disabled="loading"
          @click="load()"
        >
          刷新
        </button>
      </div>
    </div>
  </template>
  <p
    v-if="error"
    class="document-control__error"
    role="alert"
  >
    {{ error }} <button
      v-if="!kb"
      type="button"
      :disabled="loading"
      @click="load()"
    >
      重试
    </button>
  </p>
  <p
    v-if="loading"
    role="status"
  >
    正在读取文件与工作流…
  </p>

  <ControlRetrievalTest
    v-if="kb && canManage"
    v-show="workflowTab === 'retrieval'"
    :kb="kb"
    :current-documents="documents"
    @open="openVersion"
  />
  <section
    v-if="workflowTab === 'working' && canContribute && (drafts.length || draftError)"
    class="document-control__panel"
    aria-label="在线工作稿"
  >
    <p
      v-if="draftError"
      class="document-control__error"
      role="alert"
    >
      {{ draftError }}
    </p>
    <p
      v-if="drafts.length && !editorAvailable && !draftError"
      class="document-control__muted"
    >
      在线编辑暂不可用，已有工作稿保留在这里。
    </p>
    <ul class="document-control__receipt-list">
      <li
        v-for="draft in drafts.filter(item => item.name.toLowerCase().includes(query.trim().toLowerCase()))"
        :key="draft.id"
      >
        <strong>{{ draft.name }}</strong>
        <span>{{ draft.status === 'finalizing' ? '等待最终保存' : draft.status === 'failed' ? '待恢复' : '编辑中' }}</span>
        <button
          type="button"
          :disabled="!editorAvailable"
          @click="draftEditor = draft"
        >
          打开工作稿
        </button>
      </li>
    </ul>
  </section>
  <template v-if="kb && !loading && workflowTab !== 'retrieval'">
    <section
      v-if="workflowTab === 'issues'"
      class="document-control__panel"
      aria-label="分发与签收台账"
    >
      <p
        v-if="!workflow?.issues.length"
        class="document-control__empty"
      >
        暂无发放批次。
      </p>
      <details
        v-for="issue in workflow?.issues"
        :key="issue.id"
        class="document-control__issue"
      >
        <summary>
          <span>{{ allDocuments.get(issue.document_id)?.name ?? '已发放文件' }}
            <template v-if="allDocuments.get(issue.document_id)?.version_number">
              · V{{ allDocuments.get(issue.document_id)?.version_number }}
            </template>
          </span>
          <span>已签 {{ issue.recipients.filter(item => item.acknowledged_at).length }} / {{ issue.recipients.length }}</span>
        </summary>
        <ul class="document-control__receipt-list">
          <li
            v-for="recipient in issue.recipients"
            :key="recipient.user_id"
          >
            <strong>{{ recipient.display_name }}</strong>
            <span>{{ recipient.acknowledged_at ? `签收于 ${timeLabel(recipient.acknowledged_at)}` : '待签收' }}</span>
          </li>
        </ul>
      </details>
    </section>
    <section
      v-else
      class="document-control__panel document-control__table-wrap"
      :aria-label="workflowTab === 'working' ? '待处理版本' : '现行文件'"
    >
      <table
        v-if="filtered.length"
        class="document-control__table"
        :class="{ 'document-control__table--working': workflowTab === 'working' }"
      >
        <thead>
          <tr>
            <th scope="col">
              文件名称
            </th>
            <th scope="col">
              版本
            </th>
            <th scope="col">
              状态
            </th>
            <th
              v-if="canSeeWorking"
              scope="col"
            >
              解析状态
            </th>
            <th scope="col">
              {{ workflowTab === 'working' ? '更新时间' : '生效时间' }}
            </th>
            <th scope="col">
              操作
            </th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="file in filtered"
            :key="file.id"
          >
            <td><strong>{{ file.name }}</strong></td>
            <td>V{{ file.version_number ?? 1 }}</td>
            <td>
              <span
                class="document-control__badge"
                :data-status="listRevisionStatus(file)"
              >{{ listRevisionLabels[listRevisionStatus(file)] }}</span>
            </td>
            <td v-if="canSeeWorking">
              <span
                class="document-control__parse-stage"
                :data-status="file.status"
              >{{ parseStage(file) }}</span>
              <small
                v-if="documentProcessing(file.status)"
                class="document-control__meta"
              >{{ progressLabel(file.progress) }}</small>
            </td>
            <td>{{ timeLabel(file.published_at || file.updated_at) }}</td>
            <td>
              <div class="document-control__row-actions">
                <button
                  type="button"
                  @click="openVersion(file.id)"
                >
                  {{ workflowTab === 'working' ? '版本详情' : '查看原文' }}
                </button>
                <button
                  v-if="canManage && kb?.visibility === 'workspace' && file.original_available && auth.session?.user.id"
                  type="button"
                  @click="readersDocument = file"
                >
                  读取权限
                </button>
                <button
                  v-if="workflowTab === 'working' && canSubmitReview(file)"
                  type="button"
                  class="document-control__primary"
                  :disabled="reviewBusy || loading"
                  @click="openReview(file)"
                >
                  {{ listRevisionStatus(file) === 'needs-reassignment' ? '改派审批人' : '提交审批' }}
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      <p
        v-else
        class="document-control__empty"
      >
        {{ query.trim() ? '没有匹配的文件。' : workflowTab === 'working' ? '暂无待处理版本。' : '暂无已发布的现行文件。' }}
      </p>
    </section>
  </template>

  <ControlQuestion
    v-if="kb && questionOpen"
    :kb-id="kb.id"
    :library-name="kb.name"
    @close="questionOpen = false"
  />
  <ControlUpload
    v-if="upload"
    :kb-id="kbId"
    :parent="upload.parent"
    :access-user-id="kb?.visibility === 'workspace' ? auth.session?.user.id : undefined"
    @close="upload = undefined"
    @uploaded="uploaded"
  />
  <DocumentReadersDialog
    v-if="readersDocument && auth.session?.user.id"
    :kb-id="kbId"
    :document="readersDocument"
    :current-user-id="auth.session.user.id"
    @close="readersDocument = undefined"
    @saved="readersSaved"
  />
  <ControlDialog
    v-if="reviewTarget"
    :title="reassignReview ? '改派审批人' : '提交审批'"
    compact
    :busy="reviewBusy"
    @close="reviewDocumentId = undefined"
  >
    <p class="document-control__review-target">
      <strong>{{ reviewTarget.name }}</strong>
      <span class="document-control__badge">V{{ reviewTarget.version_number ?? 1 }}</span>
    </p>
    <p
      v-if="reviewError"
      class="document-control__error"
      role="alert"
    >
      {{ reviewError }}
    </p>
    <ControlReviewForm
      :key="reviewTarget.id"
      :members="reviewerCandidates"
      :busy="reviewBusy"
      :reassign="reassignReview"
      @submit="submitReview"
    />
  </ControlDialog>
  <ControlVersion
    v-if="selection"
    :key="selection.id"
    :document-id="selection.id"
    :initial-page="selection.page"
    :workflow="workflow"
    :can-manage="canManage"
    :can-contribute="canContribute"
    :can-publish="canPublish"
    :editor-available="editorAvailable"
    :actor-id="auth.session?.user.id"
    :editor-busy="draftBusy"
    :editor-error="draftError"
    @close="selection = undefined"
    @parse-retried="load(true)"
    @updated="workflowChanged"
    @revise="startVersion"
    @edit="startDraft"
  />
  <ControlLibraryAccess
    v-if="permissionsOpen"
    :kb-id="kbId"
    @close="permissionsOpen = false"
    @saved="permissionsSaved"
    @editing-changed="load(true)"
  />
  <ControlDialog
    v-if="draftForm"
    title="新建在线文档"
    :busy="draftBusy"
    compact
    @close="draftForm = false"
  >
    <form
      class="document-control__form"
      @submit.prevent="startDraft()"
    >
      <label>文件类型
        <select
          v-model="draftFormat"
          :disabled="!!draftFile || draftBusy"
        >
          <option value="docx">Word 文档（.docx）</option>
          <option value="xlsx">Excel 工作簿（.xlsx）</option>
        </select>
      </label>
      <label>名称
        <input
          v-model="draftName"
          :required="!draftFile"
          :disabled="!!draftFile"
          maxlength="150"
          :placeholder="draftFormat === 'xlsx' ? '例如 来料检验记录' : '例如 来料检验规范'"
        />
      </label>
      <label>从现有 Word 或 Excel 文件开始
        <input
          type="file"
          accept=".docx,.xlsx"
          :disabled="draftBusy"
          @change="draftFile = ($event.target as HTMLInputElement).files?.[0]"
        />
      </label>
      <p
        v-if="draftError"
        class="document-control__error"
        role="alert"
      >
        {{ draftError }}
      </p>
      <div class="document-control__actions">
        <button
          type="submit"
          class="document-control__primary"
          :disabled="draftBusy || (!draftName.trim() && !draftFile)"
        >
          {{ draftBusy ? '正在创建…' : '创建并编辑' }}
        </button>
      </div>
    </form>
  </ControlDialog>
  <ControlDraftEditor
    v-if="draftEditor"
    :key="draftEditor.id"
    :initial-draft="draftEditor"
    @close="closeDraft"
    @frozen="draftFrozen"
  />
</template>
