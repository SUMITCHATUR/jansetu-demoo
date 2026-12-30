export const MAX_EVIDENCE_COUNT = 3
export const MAX_EVIDENCE_FILE_SIZE_BYTES = 5 * 1024 * 1024

const SUPPORTED_EXTENSIONS = new Set(['.jpg', '.jpeg', '.png', '.webp'])
const SUPPORTED_TYPES = new Set(['image/jpeg', 'image/jpg', 'image/png', 'image/webp'])

export function validateEvidenceSelection(incomingFiles, existingCount = 0) {
  if (existingCount + incomingFiles.length > MAX_EVIDENCE_COUNT) {
    return 'evidenceLimitError'
  }
  for (const file of incomingFiles) {
    const extension = file.name.slice(file.name.lastIndexOf('.')).toLowerCase()
    if (!SUPPORTED_EXTENSIONS.has(extension)) return 'evidenceTypeError'
    if (file.type && !SUPPORTED_TYPES.has(file.type.toLowerCase())) {
      return 'evidenceTypeError'
    }
    if (file.size > MAX_EVIDENCE_FILE_SIZE_BYTES) return 'evidenceSizeError'
  }
  return null
}

export function removeEvidenceAt(files, index) {
  return files.filter((_, fileIndex) => fileIndex !== index)
}
