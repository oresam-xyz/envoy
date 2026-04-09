import { createRouter, createWebHashHistory } from 'vue-router'
import OverviewView from '../views/OverviewView.vue'
import CompaniesView from '../views/CompaniesView.vue'
import PipelineView from '../views/PipelineView.vue'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', component: OverviewView },
    { path: '/pipeline', component: PipelineView },
    { path: '/companies', component: CompaniesView },
    { path: '/orchestrator', component: () => import('../views/OrchestratorView.vue') },
    { path: '/profile',  component: () => import('../views/ProfileView.vue') },
    { path: '/settings', component: () => import('../views/SettingsView.vue') },
    { path: '/review',   component: () => import('../views/ReviewView.vue') },
  ],
})

export default router
