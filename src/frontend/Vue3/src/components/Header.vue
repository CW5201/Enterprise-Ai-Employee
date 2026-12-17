<template>
  <el-header class="app-header">
    <div class="header-inner">
      <div class="header-left">
        <el-button
          class="collapse-btn"
          text
          :icon="layout.collapsed ? Expand : Fold"
          aria-label="折叠 / 展开侧边栏"
          @click="layout.toggle()"
        />
        <span class="header-title">{{ pageTitle }}</span>
      </div>
      <div class="header-right">
        <el-tag v-if="auth.isOpenMode" size="small" type="info" class="mode-tag">
          演示模式
        </el-tag>
        <el-dropdown trigger="click">
          <span class="header-user" data-testid="header-user">
            <el-avatar :size="28">
              <el-icon><User /></el-icon>
            </el-avatar>
            <span class="header-user-name">{{ displayName }}</span>
            <span v-if="auth.primaryRole" class="header-user-role">{{ auth.primaryRole }}</span>
          </span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item>
                <router-link :to="{ name: 'settings' }">系统设置</router-link>
              </el-dropdown-item>
              <el-dropdown-item
                v-if="auth.authenticated"
                divided
                data-testid="logout"
                @click="signOut"
              >
                退出登录
              </el-dropdown-item>
              <el-dropdown-item v-else-if="!auth.isOpenMode" @click="goLogin">
                登录
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>
  </el-header>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Expand, Fold, User } from '@element-plus/icons-vue'
import { useLayoutStore } from '@/stores/layout'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const layout = useLayoutStore()
const auth = useAuthStore()

const pageTitle = computed(() => (route.meta?.title as string | undefined) ?? 'Enterprise AI Employee')

const displayName = computed(() => auth.displayName || '用户')

async function signOut(): Promise<void> {
  await auth.logout()
  router.replace(auth.required ? { name: 'login' } : { name: 'dashboard' })
}

function goLogin(): void {
  router.push({ name: 'login', query: { redirect: route.fullPath } })
}
</script>

<style scoped>
.app-header {
  height: var(--eae-header-height);
  background: var(--eae-surface);
  border-bottom: 1px solid var(--eae-border);
}

.header-inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  height: 100%;
}

.header-left {
  display: flex;
  align-items: center;
  gap: var(--eae-space-2);
  min-width: 0;
}

/* optically align the icon with the 20px content gutter below */
.collapse-btn {
  margin-left: -6px;
  padding: 6px;
}

.header-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--eae-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.header-right {
  display: flex;
  align-items: center;
  gap: var(--eae-space-4);
}

.mode-tag {
  user-select: none;
}

.header-user {
  display: flex;
  align-items: center;
  gap: var(--eae-space-2);
  cursor: pointer;
  color: var(--eae-text-primary);
}

.header-user-name {
  font-size: 13px;
}

.header-user-role {
  font-size: 11px;
  color: var(--eae-text-secondary);
  border: 1px solid var(--eae-border);
  border-radius: 8px;
  padding: 0 6px;
  line-height: 16px;
}
</style>
