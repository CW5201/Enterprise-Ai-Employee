<template>
  <div class="login-page">
    <div class="login-card">
      <div class="login-brand">
        <div class="login-logo">EAE</div>
        <div>
          <div class="login-title">Enterprise AI Employee</div>
          <div class="login-sub">企业 AI 员工工作台</div>
        </div>
      </div>

      <template v-if="auth.isOpenMode && !auth.authenticated">
        <el-alert
          type="success"
          :closable="false"
          show-icon
          title="当前为开放演示模式"
          description="服务端 EAE_AUTH_MODE=off，无需登录即可使用。配置管理员并把模式切到 required 后，此页就是入口。"
          class="login-alert"
        />
        <el-button type="primary" class="login-submit" @click="enterApp">
          进入工作台
        </el-button>
      </template>

      <template v-else>
        <el-form
          class="login-form"
          label-position="top"
          :disabled="auth.loading"
          @submit.prevent="submit"
        >
          <el-form-item label="用户名">
            <el-input
              v-model="username"
              name="username"
              autocomplete="username"
              placeholder="例如 demo-admin"
              data-testid="login-username"
              @keyup.enter="submit"
            />
          </el-form-item>
          <el-form-item label="密码">
            <el-input
              v-model="password"
              name="password"
              type="password"
              autocomplete="current-password"
              show-password
              placeholder="请输入密码"
              data-testid="login-password"
              @keyup.enter="submit"
            />
          </el-form-item>
          <div v-if="auth.error" class="login-error" role="alert">
            {{ auth.error }}
          </div>
          <el-button
            type="primary"
            class="login-submit"
            native-type="submit"
            :loading="auth.loading"
            data-testid="login-submit"
          >
            登录
          </el-button>
        </el-form>

        <div class="login-foot">
          账号由部署时的 seed 创建：EAE_ADMIN_*（管理员）与 EAE_APPROVER_*（审批人）。
          四眼原则要求审批人与申请人不是同一账号。
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const username = ref('')
const password = ref('')

function target(): string {
  const redirect = route.query.redirect
  return typeof redirect === 'string' && redirect.startsWith('/') ? redirect : '/dashboard'
}

function enterApp(): void {
  router.replace(target())
}

async function submit(): Promise<void> {
  if (!username.value.trim() || !password.value) return
  const ok = await auth.login(username.value, password.value)
  if (ok) {
    password.value = ''
    router.replace(target())
  }
}

onMounted(async () => {
  await auth.bootstrap()
  // Already signed in: the login page has nothing to offer.
  if (auth.authenticated) enterApp()
})
</script>

<style scoped>
.login-page {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  padding: var(--eae-space-5);
  background: var(--eae-bg);
}

.login-card {
  width: 100%;
  max-width: 400px;
  background: var(--eae-surface);
  border: 1px solid var(--eae-border);
  border-radius: var(--eae-radius);
  box-shadow: var(--eae-shadow);
  padding: var(--eae-space-5);
}

.login-brand {
  display: flex;
  align-items: center;
  gap: var(--eae-space-3);
  margin-bottom: var(--eae-space-5);
}

.login-logo {
  width: 40px;
  height: 40px;
  border-radius: var(--eae-radius-sm);
  background: var(--eae-primary);
  color: #fff;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.5px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.login-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--eae-text-primary);
}

.login-sub {
  font-size: 12px;
  color: var(--eae-text-secondary);
  margin-top: 2px;
}

.login-alert {
  margin-bottom: var(--eae-space-4);
}

.login-form {
  display: flex;
  flex-direction: column;
}

.login-error {
  margin-bottom: var(--eae-space-3);
  padding: var(--eae-space-2) var(--eae-space-3);
  border-radius: var(--eae-radius-sm);
  background: #fef0f0;
  color: #c45656;
  font-size: 13px;
}

.login-submit {
  width: 100%;
}

.login-foot {
  margin-top: var(--eae-space-4);
  font-size: 12px;
  line-height: 1.6;
  color: var(--eae-text-secondary);
}
</style>
