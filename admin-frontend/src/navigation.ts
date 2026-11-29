import { Activity, Bell, Boxes, ClipboardList, Database, FileText, LayoutDashboard, ListChecks, Server, Settings, Shield, Smartphone, Users } from '@lucide/vue'
import type { NavigationGroup } from '../../frontend/src/shared/navigation'

export const navigation: NavigationGroup[] = [
  { title: '平台', items: [
    { path: '/overview', title: '管理总览', icon: LayoutDashboard },
    { path: '/users', title: '用户与审核', icon: Users, phase: 2, description: '查看用户账号并审核注册申请。' },
    { path: '/roles', title: '角色权限', icon: Shield, phase: 2, description: '配置系统角色及权限。' },
    { path: '/teams', title: '团队', icon: Boxes, phase: 3, description: '查看团队及成员关系。' },
    { path: '/audit', title: '审计', icon: ListChecks, phase: 2, description: '查看授权范围内的平台管理操作。' },
  ] },
  { title: '资源与运维', items: [
    { path: '/models', title: '模型与调用', icon: Activity, phase: 6, description: '查看模型配置和调用统计。' },
    { path: '/prompts', title: 'Prompt 模板', icon: FileText, phase: 7, description: '维护经过审核的提示词模板及版本。' },
    { path: '/tasks', title: '任务队列', icon: ClipboardList, phase: 8, description: '跟踪持久化测试任务和运行状态。' },
    { path: '/nodes', title: '执行节点', icon: Server, phase: 8, description: '查看执行节点状态和能力。' },
    { path: '/devices', title: '设备', icon: Smartphone, phase: 11, description: '查看 Android 设备资源。' },
    { path: '/storage', title: '存储', icon: Database, phase: 13, description: '查看存储状态及保留策略。' },
    { path: '/monitoring', title: '平台监控', icon: Activity, phase: 13, description: '查看企业部署的运行指标和告警。' },
    { path: '/announcements', title: '公告', icon: Bell, phase: 13, description: '管理平台通知和运行公告。' },
    { path: '/settings', title: '平台配置', icon: Settings, phase: 2, description: '配置注册及平台安全策略。' },
  ] },
]
