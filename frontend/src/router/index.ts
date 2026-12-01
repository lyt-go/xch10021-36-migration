import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import VersioningView from '@/views/VersioningView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/versioning', name: 'versioning', component: VersioningView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
