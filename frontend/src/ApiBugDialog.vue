<script setup lang="ts">
import { computed, ref } from 'vue'
import StatusMessage from './shared/StatusMessage.vue'
import { describeError } from './shared/session'
import { apiWrite, type BugDraft, type BugSource } from './apiWorkspace'

const props = defineProps<{ source: BugSource }>()
const emit = defineEmits<{ close: []; saved: [draft: BugDraft] }>()
const title = ref(('[接口异常] ' + props.source.name + ' 返回 HTTP ' + props.source.result.status_code).slice(0, 120))
const severity = ref('major')
const assignee = ref('')
const saving = ref(false)
const error = ref('')
const evidence = computed(() => {
  const result = props.source.result
  const request = result.actual_request
  return [
    '[请求] ' + (request ? request.method + ' ' + request.url : props.source.name),
    '[状态] HTTP ' + result.status_code,
    '[请求体] ' + (request?.body || ''),
    '[响应体] ' + result.body,
  ].join('\n')
})

async function save() {
  if (!title.value.trim() || saving.value) return
  saving.value = true
  error.value = ''
  try {
    const { name: _name, result: _result, ...source } = props.source
    const draft = await apiWrite<BugDraft>('/bug-drafts', 'POST', {
      ...source, title: title.value.trim(), severity: severity.value, assignee: assignee.value.trim(),
    })
    emit('saved', draft)
  } catch (failure) {
    error.value = describeError(failure)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="modal-bg open" @click.self="!saving && emit('close')" @keydown.esc.stop="!saving && emit('close')">
    <section class="modal md" role="dialog" aria-modal="true" aria-label="失败一键转 Bug 草稿">
      <div class="modal-head">
        <h2>失败一键转 Bug 草稿</h2>
        <button class="icon-btn" type="button" aria-label="关闭" :disabled="saving" @click="emit('close')">✕</button>
      </div>
      <div class="modal-body">
        <label class="field">Bug 标题 *<input class="input" v-model="title" maxlength="120" :disabled="saving" @keydown.enter.prevent="save"></label>
        <div class="form-2">
          <label class="field">严重程度<select class="select" v-model="severity" :disabled="saving">
            <option value="fatal">致命</option><option value="major">严重</option><option value="normal">一般</option>
          </select></label>
          <label class="field">指派处理人<input class="input" v-model="assignee" maxlength="80" :disabled="saving" placeholder="填写建议处理人"></label>
        </div>
        <label class="field">自动附带请求/响应证据<textarea class="textarea mono" rows="6" :value="evidence" readonly></textarea></label>
        <StatusMessage :message="error" />
      </div>
      <div class="modal-foot">
        <button class="btn secondary sm" type="button" :disabled="saving" @click="emit('close')">取消</button>
        <button class="btn primary sm" type="button" :disabled="saving || !title.trim()" @click="save">保存 Bug 草稿</button>
      </div>
    </section>
  </div>
</template>
