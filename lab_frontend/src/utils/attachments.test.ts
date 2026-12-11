import { describe, expect, it } from 'vitest'
import {
  MAX_ATTACHMENTS, MAX_TEXT_BYTES, MAX_TOTAL_IMAGE_BYTES, MAX_TOTAL_TEXT_BYTES,
  attachmentCountError, attachmentTotalError, imageFileError, textFileError,
} from './attachments'

const file = (name: string, type: string, size: number) => ({ name, type, size })

describe('attachment validation', () => {
  it('caps the number of attachments per message', () => {
    expect(attachmentCountError(MAX_ATTACHMENTS - 1)).toBeNull()
    expect(attachmentCountError(MAX_ATTACHMENTS)).toContain(`Up to ${MAX_ATTACHMENTS}`)
  })

  it('accepts text files by mime type or extension and rejects binaries', () => {
    expect(textFileError(file('notes.md', '', 100))).toBeNull()
    expect(textFileError(file('data.csv', 'text/csv', 100))).toBeNull()
    expect(textFileError(file('photo.png', 'image/png', 100))).toContain('not a supported text file')
    expect(textFileError(file('notes.txt', 'text/plain', MAX_TEXT_BYTES + 1))).toContain('200 KB')
  })

  it('caps the total text and image payload', () => {
    expect(attachmentTotalError(MAX_TOTAL_TEXT_BYTES, MAX_TOTAL_IMAGE_BYTES)).toBeNull()
    expect(attachmentTotalError(MAX_TOTAL_TEXT_BYTES + 1, 0)).toContain('total budget')
    expect(attachmentTotalError(0, MAX_TOTAL_IMAGE_BYTES + 1)).toContain('total budget')
  })

  it('accepts raster images and enforces the size cap', () => {
    expect(imageFileError(file('plate.jpg', 'image/jpeg', 1024))).toBeNull()
    expect(imageFileError(file('plate.jpg', 'image/jpeg', 7 * 1024 * 1024))).toContain('6 MB')
    expect(imageFileError(file('notes.md', 'text/markdown', 100))).toContain('not an image')
  })
})
