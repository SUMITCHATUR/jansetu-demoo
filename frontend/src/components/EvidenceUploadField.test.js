import assert from 'node:assert/strict'
import test from 'node:test'
import {
  MAX_EVIDENCE_FILE_SIZE_BYTES,
  MAX_EVIDENCE_COUNT,
  removeEvidenceAt,
  validateEvidenceSelection,
} from './evidenceValidation.js'

function fakeFile(name, type = 'image/jpeg', size = 1024) {
  return { name, type, size }
}

test('accepts supported image extensions and types', () => {
  assert.equal(
    validateEvidenceSelection([
      fakeFile('road.jpg'),
      fakeFile('drain.png', 'image/png'),
      fakeFile('street.webp', 'image/webp'),
    ]),
    null
  )
})

test('rejects unsupported extensions and mismatched types', () => {
  assert.equal(validateEvidenceSelection([fakeFile('document.pdf')]), 'evidenceTypeError')
  assert.equal(
    validateEvidenceSelection([fakeFile('photo.jpg', 'application/pdf')]),
    'evidenceTypeError'
  )
})

test('enforces three images and the per-file size limit', () => {
  assert.equal(
    validateEvidenceSelection([fakeFile('fourth.jpg')], MAX_EVIDENCE_COUNT),
    'evidenceLimitError'
  )
  assert.equal(
    validateEvidenceSelection([
      fakeFile('large.jpg', 'image/jpeg', MAX_EVIDENCE_FILE_SIZE_BYTES + 1),
    ]),
    'evidenceSizeError'
  )
  assert.equal(
    validateEvidenceSelection([
      fakeFile('limit.jpg', 'image/jpeg', MAX_EVIDENCE_FILE_SIZE_BYTES),
    ]),
    null
  )
})

test('removes only the selected evidence item so it can be replaced', () => {
  const files = [fakeFile('one.jpg'), fakeFile('two.jpg'), fakeFile('three.jpg')]
  assert.deepEqual(removeEvidenceAt(files, 1), [files[0], files[2]])
})
