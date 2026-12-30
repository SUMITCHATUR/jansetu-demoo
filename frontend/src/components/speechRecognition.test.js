import assert from 'node:assert/strict'
import test from 'node:test'
import {
  createSpeechRecognition,
  DEFAULT_VOICE_LANGUAGE,
  getSpeechRecognitionConstructor,
  VOICE_LANGUAGES,
} from './speechRecognition.js'

class FakeSpeechRecognition {
  start() {
    this.onstart?.()
  }

  stop() {
    this.onend?.()
  }
}

test('defaults to Hindi and supports both browser constructor names', () => {
  assert.equal(DEFAULT_VOICE_LANGUAGE, 'hi-IN')
  assert.deepEqual(
    VOICE_LANGUAGES.map(({ code }) => code),
    ['en-IN', 'hi-IN', 'mr-IN'],
  )
  assert.equal(
    getSpeechRecognitionConstructor({ SpeechRecognition: FakeSpeechRecognition }),
    FakeSpeechRecognition,
  )
  assert.equal(
    getSpeechRecognitionConstructor({ webkitSpeechRecognition: FakeSpeechRecognition }),
    FakeSpeechRecognition,
  )
  assert.equal(getSpeechRecognitionConstructor({}), null)
})

test('configures the selected language and emits only recognized text', () => {
  const transcripts = []
  const states = []
  let recognition
  recognition = createSpeechRecognition({
    language: 'mr-IN',
    recognitionConstructor: FakeSpeechRecognition,
    onTranscript: (text) => transcripts.push(text),
    onListeningChange: (listening) => states.push(listening),
  })

  assert.equal(recognition.lang, 'mr-IN')
  assert.equal(recognition.continuous, false)
  assert.equal(recognition.interimResults, false)
  recognition.start()
  recognition.onresult({
    results: [
      Object.assign([{ transcript: 'पहिला भाग' }], { isFinal: true }),
      Object.assign([{ transcript: 'दुसरा भाग' }], { isFinal: true }),
      Object.assign([{ transcript: 'unfinished' }], { isFinal: false }),
    ],
  })
  recognition.stop()

  assert.deepEqual(transcripts, ['पहिला भाग दुसरा भाग'])
  assert.deepEqual(states, [true, false])
})

test('reports empty recognition and forwards browser errors without duplicating empty results', () => {
  const errors = []
  let emptyResults = 0
  const recognition = createSpeechRecognition({
    recognitionConstructor: FakeSpeechRecognition,
    onError: (error) => errors.push(error),
    onNoTranscript: () => {
      emptyResults += 1
    },
  })

  recognition.start()
  recognition.onend()
  recognition.start()
  recognition.onerror({ error: 'not-allowed' })
  recognition.onend()

  assert.equal(emptyResults, 1)
  assert.deepEqual(errors, ['not-allowed'])
})

test('returns unavailable when the browser has no speech recognition API', () => {
  assert.equal(createSpeechRecognition({ recognitionConstructor: null }), null)
})
