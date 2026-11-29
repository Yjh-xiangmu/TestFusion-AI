import type { Component } from 'vue'

export interface NavigationItem {
  path: string
  title: string
  icon: Component
  description?: string
  phase?: number
}

export interface NavigationGroup {
  title: string
  items: NavigationItem[]
}
