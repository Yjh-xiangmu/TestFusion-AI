import type { SqlKnowledgeDocument, SqlKnowledgeRelation, SqlTableNote } from './apiWorkspace'

export type SqlKnowledgeContent = Pick<SqlKnowledgeDocument, 'table_notes' | 'relations'>
export type SqlImportedRelation = SqlKnowledgeRelation & { evidence: string; source: 'document' | 'foreign_key' }
export type SqlKnowledgeImportPreview = {
  table_notes: SqlTableNote[]
  relations: SqlImportedRelation[]
  unmatched: string[]
}

export function sqlRelationIdentity(relation: Pick<SqlKnowledgeRelation, 'from_table' | 'to_table' | 'columns'>) {
  const pairs = relation.columns.map(pair => {
    const left = JSON.stringify([relation.from_table, pair.from_column])
    const right = JSON.stringify([relation.to_table, pair.to_column])
    return JSON.stringify([left, right].sort())
  })
  return JSON.stringify(pairs.sort())
}

export function mergeTableNotes(existing: SqlTableNote[], drafts: SqlTableNote[]) {
  const tables = new Map(existing.map(table => [table.name, table]))
  for (const draft of drafts) {
    const current = tables.get(draft.name)
    const fields = new Map(current?.fields.map(field => [field.name, field]))
    for (const field of draft.fields) {
      const saved = fields.get(field.name)
      fields.set(field.name, {
        name: field.name,
        description: saved?.description || field.description,
        unit: saved?.unit || field.unit,
        values: saved?.values || field.values,
      })
    }
    const aliases = current?.aliases ?? []
    const added = draft.aliases.flatMap(alias => alias.split(/[,，、\n]+/).map(part => part.trim()).filter(Boolean))
    tables.set(draft.name, {
      name: draft.name,
      description: current?.description || draft.description,
      aliases: [...new Set([...aliases, ...added])].slice(0, Math.max(aliases.length, 12)),
      fields: [...fields.values()],
    })
  }
  return [...tables.values()]
}
