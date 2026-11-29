<script setup lang="ts">
import { ref } from 'vue'
import { ArrowRight, Eye, EyeOff, FlaskConical, LoaderCircle, ShieldCheck } from '@lucide/vue'
import BrandMark from './BrandMark.vue'
import StatusMessage from './StatusMessage.vue'
import ThemeButton from './ThemeButton.vue'
import { describeError, register, signIn } from './session'

const props = defineProps<{ mode: 'login' | 'register'; admin?: boolean; registered?: boolean }>()
const emit = defineEmits<{ authenticated: []; registered: [] }>()
const identifier = ref('')
const email = ref('')
const password = ref('')
const repeatPassword = ref('')
const visible = ref(false)
const submitting = ref(false)
const error = ref('')
const usernamePattern = String.raw`[a-zA-Z0-9][a-zA-Z0-9_.\-]{2,31}`

async function submit() {
  error.value = ''
  if (props.mode === 'register') {
    const length = Array.from(password.value).length
    if (length < 12 || length > 128 || !password.value.trim()) {
      error.value = '密码须包含 12–128 个字符，并且不能全为空白。'
      return
    }
    if (password.value !== repeatPassword.value) {
      error.value = '两次输入的密码不一致。'
      return
    }
  }

  submitting.value = true
  try {
    if (props.mode === 'register') {
      await register(identifier.value, email.value, password.value)
      emit('registered')
    } else {
      await signIn(identifier.value, password.value)
      emit('authenticated')
    }
  } catch (failure) {
    error.value = describeError(failure)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <main class="auth-page" :class="{ 'admin-auth': admin }">
    <section class="auth-aside" :aria-label="admin ? '管理后台' : '测试工作台'">
      <div class="auth-brand"><BrandMark /><strong>TestFusion AI</strong></div>
      <div class="auth-aside-copy">
        <component :is="admin ? ShieldCheck : FlaskConical" :size="29" :stroke-width="1.7" aria-hidden="true" />
        <p class="auth-display">{{ admin ? '平台管理后台' : '测试与质量工作台' }}</p>
        <p>{{ admin ? '使用系统管理员账号查看平台运行状态。' : '企业内部测试资产与质量管理平台。' }}</p>
      </div>
      <div class="auth-art" aria-hidden="true">
        <span class="auth-orbit orbit-one"></span><span class="auth-orbit orbit-two"></span>
        <span class="auth-orbit orbit-three"></span><span class="auth-orbit orbit-four"></span>
      </div>
      <small class="auth-aside-footer">TestFusion AI</small>
    </section>
    <section class="auth-main">
      <header class="auth-tools"><div class="auth-mobile-brand"><BrandMark /><strong>TestFusion AI</strong></div><ThemeButton /></header>
      <div class="auth-form-wrap">
        <h1>{{ mode === 'register' ? '创建账号' : admin ? '登录管理后台' : '登录工作台' }}</h1>
        <p class="auth-intro">{{ mode === 'register' ? '填写账号信息，加入测试工作台。' : '使用用户名或企业邮箱登录。' }}</p>
        <StatusMessage v-if="registered && !error" message="注册成功，请登录。" tone="success" />
        <StatusMessage :message="error" />
        <form class="auth-form" :aria-busy="submitting" @submit.prevent="submit">
          <div class="field">
            <label for="identifier">{{ mode === 'register' ? '用户名' : '用户名或邮箱' }}</label>
            <input id="identifier" v-model.trim="identifier" autocomplete="username" required
              :maxlength="mode === 'register' ? 32 : 254"
              :pattern="mode === 'register' ? usernamePattern : undefined"
              :aria-describedby="mode === 'register' ? 'username-hint' : undefined"
              :placeholder="mode === 'register' ? '请输入用户名' : '请输入用户名或邮箱'">
            <small v-if="mode === 'register'" id="username-hint">使用 3–32 个英文字母、数字、下划线、句点或连字符，以字母或数字开头。</small>
          </div>
          <div v-if="mode === 'register'" class="field">
            <label for="email">邮箱</label>
            <input id="email" v-model.trim="email" type="email" autocomplete="email" maxlength="254" required placeholder="请输入邮箱">
          </div>
          <div class="field">
            <label for="password">密码</label>
            <div class="password-field">
              <input id="password" v-model="password" :type="visible ? 'text' : 'password'"
                :autocomplete="mode === 'register' ? 'new-password' : 'current-password'"
                required placeholder="请输入密码"
                :aria-describedby="mode === 'register' ? 'password-hint' : undefined">
              <button class="icon-button" type="button" :aria-label="visible ? '隐藏密码' : '显示密码'" @click="visible = !visible">
                <EyeOff v-if="visible" :size="17" aria-hidden="true" />
                <Eye v-else :size="17" aria-hidden="true" />
              </button>
            </div>
            <small v-if="mode === 'register'" id="password-hint">密码长度为 12–128 个字符。</small>
          </div>
          <div v-if="mode === 'register'" class="field">
            <label for="repeat-password">确认密码</label>
            <input id="repeat-password" v-model="repeatPassword" :type="visible ? 'text' : 'password'"
              autocomplete="new-password" required placeholder="请再次输入密码">
          </div>
          <button class="button primary auth-submit" type="submit" :disabled="submitting">
            {{ mode === 'register' ? '注册' : '登录' }}
            <LoaderCircle v-if="submitting" :size="16" class="spinner" aria-hidden="true" />
            <ArrowRight v-else :size="16" aria-hidden="true" />
          </button>
        </form>
        <p v-if="!admin" class="auth-switch">
          {{ mode === 'register' ? '已有账号？' : '还没有账号？' }}
          <RouterLink :to="mode === 'register' ? '/login' : '/register'">{{ mode === 'register' ? '返回登录' : '注册账号' }}</RouterLink>
        </p>
      </div>
    </section>
  </main>
</template>
