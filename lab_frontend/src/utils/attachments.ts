export const MAX_ATTACHMENTS = 5
export const MAX_IMAGE_BYTES = 6 * 1024 * 1024
export const MAX_TEXT_BYTES = 200 * 1024
export const MAX_TOTAL_TEXT_BYTES = 400 * 1024
export const MAX_TOTAL_IMAGE_BYTES = 20 * 1024 * 1024
export const MAX_IMAGE_DIMENSION = 1568

const TEXT_EXTENSIONS = /\.(txt|md|markdown|csv|tsv|json|ya?ml|log)$/i

export interface PendingImage {
  data: string
  mimeType: string
  name?: string
  size?: number
}

export interface PendingTextFile {
  name: string
  content: string
  size?: number
}

function humanSize(bytes: number) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

export function isImageFile(file: { name: string; type: string }): boolean {
  return file.type.startsWith('image/')
}

export function attachmentCountError(current: number, adding = 1): string | null {
  if (current + adding <= MAX_ATTACHMENTS) return null
  return `Up to ${MAX_ATTACHMENTS} attachments per message.`
}

export function attachmentTotalError(textBytes: number, imageBytes: number): string | null {
  if (textBytes > MAX_TOTAL_TEXT_BYTES) {
    return `Text attachments exceed the ${humanSize(MAX_TOTAL_TEXT_BYTES)} total budget.`
  }
  if (imageBytes > MAX_TOTAL_IMAGE_BYTES) {
    return `Image attachments exceed the ${humanSize(MAX_TOTAL_IMAGE_BYTES)} total budget.`
  }
  return null
}

export function imageFileError(file: { name: string; size: number; type: string }): string | null {
  if (!isImageFile(file)) return `${file.name} is not an image.`
  if (file.size > MAX_IMAGE_BYTES) {
    return `${file.name} is ${humanSize(file.size)}; images must be 6 MB or smaller.`
  }
  return null
}

export function textFileError(file: { name: string; size: number; type: string }): string | null {
  if (file.size > MAX_TEXT_BYTES) {
    return `${file.name} is ${humanSize(file.size)}; text attachments must be 200 KB or smaller.`
  }
  const isText = file.type.startsWith('text/') || file.type === 'application/json'
    || TEXT_EXTENSIONS.test(file.name)
  return isText ? null : `${file.name} is not a supported text file.`
}

function readAsDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result || '')
      resolve(result.includes(',') ? result.split(',')[1] : result)
    }
    reader.onerror = () => reject(reader.error || new Error('Could not read the image.'))
    reader.readAsDataURL(blob)
  })
}

async function resizeToJpeg(bitmap: ImageBitmap): Promise<Blob> {
  const scale = Math.min(1, MAX_IMAGE_DIMENSION / Math.max(bitmap.width, bitmap.height))
  const width = Math.max(1, Math.round(bitmap.width * scale))
  const height = Math.max(1, Math.round(bitmap.height * scale))
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const context = canvas.getContext('2d')
  if (!context) throw new Error('This browser cannot resize images.')
  context.fillStyle = '#ffffff'
  context.fillRect(0, 0, width, height)
  context.drawImage(bitmap, 0, 0, width, height)
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      blob => blob ? resolve(blob) : reject(new Error('Could not resize the image.')),
      'image/jpeg',
      0.82,
    )
  })
}

/**
 * Convert an image attachment to base64. Large images are downscaled to
 * 1568 px and re-encoded as JPEG so a phone photo fits the request budget.
 */
export async function prepareImage(file: File): Promise<PendingImage> {
  const error = imageFileError(file)
  if (error) throw new Error(error)
  if (typeof createImageBitmap === 'function') {
    try {
      const bitmap = await createImageBitmap(file)
      try {
        const scale = Math.min(1, MAX_IMAGE_DIMENSION / Math.max(bitmap.width, bitmap.height))
        if (scale === 1 && file.size <= 1024 * 1024) {
          const data = await readAsDataUrl(file)
          return { data, mimeType: file.type || 'image/jpeg', name: file.name, size: file.size }
        }
        const blob = await resizeToJpeg(bitmap)
        const data = await readAsDataUrl(blob)
        return { data, mimeType: 'image/jpeg', name: file.name, size: blob.size }
      } finally {
        bitmap.close()
      }
    } catch (e) {
      // Fall through to the raw file; imageFileError already enforced the cap.
    }
  }
  const data = await readAsDataUrl(file)
  return { data, mimeType: file.type || 'image/jpeg', name: file.name, size: file.size }
}
