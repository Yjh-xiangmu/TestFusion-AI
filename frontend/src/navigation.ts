import {
  Activity, BarChart3, Boxes, Bug, ClipboardCheck, Database, FileText, FlaskConical,
  FolderKanban, Gauge, LayoutDashboard, ListChecks, Monitor, Network, PlayCircle,
  Settings, ShieldCheck, Smartphone, Sparkles, UserRound, Users, Workflow,
} from '@lucide/vue'
import type { NavigationGroup } from './shared/navigation'

export const navigation: NavigationGroup[] = [
  { title: '工作空间', items: [
    { path: '/dashboard', title: '工作台', icon: LayoutDashboard },
    { path: '/projects', title: '项目管理', icon: FolderKanban, phase: 3, description: '维护项目、成员、版本与测试环境。' },
  ] },
  { title: '测试管理', items: [
    { path: '/requirements', title: '需求管理', icon: FileText, phase: 4, description: '整理需求、验收标准及关联用例。' },
    { path: '/cases', title: '测试用例管理', icon: ListChecks, phase: 4, description: '维护测试用例、版本和评审记录。' },
    { path: '/plans', title: '测试计划', icon: ClipboardCheck, phase: 5, description: '按项目版本分配测试任务及执行人员。' },
    { path: '/runs', title: '测试执行', icon: PlayCircle, phase: 5, description: '跟踪执行进度、结果和失败证据。' },
    { path: '/defects', title: 'Bug 管理', icon: Bug, phase: 5, description: '跟踪缺陷、处理状态和回归结果。' },
  ] },
  { title: '自动化测试', items: [
    { path: '/api-tests', title: '接口测试', icon: Network, phase: 8, description: '按项目和模块调试接口、编排业务流程并查看执行结果。' },
    { path: '/performance', title: '性能测试', icon: Gauge, phase: 9, description: '在授权目标上执行性能测试并核查指标。' },
    { path: '/web-ui', title: 'Web UI 测试', icon: Monitor, phase: 10, description: '维护页面元素和步骤，查看自动化测试证据。' },
    { path: '/mobile', title: 'APP 测试', icon: Smartphone, phase: 11, description: '管理 Android 测试设备、应用包和执行记录。' },
    { path: '/database-tests', title: '数据库测试', icon: Database, phase: 12, description: '配置经授权的数据源和只读断言。' },
    { path: '/security-tests', title: '安全测试', icon: ShieldCheck, phase: 12, description: '管理授权范围、防御性核查和修复跟踪。' },
    { path: '/scenarios', title: '场景编排', icon: Workflow, phase: 12, description: '组织跨模块步骤及数据传递。' },
  ] },
  { title: '智能与报告', items: [
    { path: '/ai', title: 'AI 智能中心', icon: Sparkles, phase: 7, description: '生成需求和用例草稿并进行人工审核。' },
    { path: '/ai/models', title: 'AI 模型配置', icon: Boxes, phase: 6, description: '维护模型连接、授权范围和使用记录。' },
    { path: '/reports', title: '测试报告', icon: BarChart3, phase: 5, description: '查看基于实际执行和缺陷记录的统计。' },
  ] },
  { title: '设置', items: [
    { path: '/teams', title: '团队管理', icon: Users, phase: 3, description: '管理团队成员及项目授权。' },
    { path: '/settings', title: '系统设置', icon: Settings, phase: 2, description: '管理平台基础设置和授权策略。' },
    { path: '/profile', title: '个人中心', icon: UserRound },
  ] },
]

export const overviewMetrics = [
  { key: 'projects', title: '项目', icon: FolderKanban, accent: 'indigo' },
  { key: 'cases', title: '测试用例', icon: ListChecks, accent: 'teal' },
  { key: 'runs', title: '测试执行', icon: FlaskConical, accent: 'blue' },
  { key: 'defects', title: '缺陷', icon: Activity, accent: 'amber' },
] as const
