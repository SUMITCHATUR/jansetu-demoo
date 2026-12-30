export const DEFAULT_VOICE_LANGUAGE = 'hi-IN'

export const VOICE_LANGUAGES = [
  { code: 'en-IN', label: 'English' },
  { code: 'hi-IN', label: 'हिंदी' },
  { code: 'mr-IN', label: 'मराठी' },
]

export function getSpeechRecognitionConstructor(scope = globalThis) {
  return scope?.SpeechRecognition || scope?.webkitSpeechRecognition || null
}

export function normalizeRecognitionError(error) {
  if (typeof error === 'string') return error
  return error?.error || error?.name || 'unknown'
}

export function createSpeechRecognition({
  language = DEFAULT_VOICE_LANGUAGE,
  onTranscript = () => {},
  onError = () => {},
  onListeningChange = () => {},
  onNoTranscript = () => {},
  recognitionConstructor = getSpeechRecognitionConstructor(),
} = {}) {
  if (!recognitionConstructor) return null

  const recognition = new recognitionConstructor()
  recognition.lang = language
  recognition.continuous = false
  recognition.interimResults = false

  let transcriptReceived = false
  let recognitionErrorOccurred = false

  recognition.onstart = () => {
    transcriptReceived = false
    recognitionErrorOccurred = false
    onListeningChange(true)
  }

  recognition.onresult = (event) => {
    const transcript = Array.from(event.results || [])
      .filter((result) => result.isFinal !== false)
      .map((result) => result[0]?.transcript || '')
      .join(' ')
      .trim()

    if (transcript) {
      transcriptReceived = true
      onTranscript(transcript)
    }
  }

  recognition.onerror = (event) => {
    recognitionErrorOccurred = true
    onListeningChange(false)
    onError(normalizeRecognitionError(event))
  }

  recognition.onend = () => {
    onListeningChange(false)
    if (!transcriptReceived && !recognitionErrorOccurred) onNoTranscript()
  }

  return recognition
}
