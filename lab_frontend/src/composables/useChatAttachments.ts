import { ElMessage } from 'element-plus'
import { attachmentCountError, attachmentTotalError, prepareImage, textFileError } from '../utils/attachments'
import { nextTick, type Ref } from 'vue'

// Chat scrolling, file attachments (images / text files) and copy.
type Image = { data: string; mimeType: string; size?: number }
type TextFile = { name: string; content: string; size?: number }

export interface ChatAttachmentsContext {
  chatNearBottom: Ref<boolean>
  chatScroll: Ref<HTMLElement | null>
  fileInputRef: Ref<HTMLInputElement | null>
  pendingImages: Ref<Image[]>
  pendingTextFiles: Ref<TextFile[]>
}

export function useChatAttachments(ctx: ChatAttachmentsContext) {
  const {
    chatNearBottom, chatScroll, fileInputRef, pendingImages, pendingTextFiles
  } = ctx

  const CHAT_NEAR_BOTTOM_PX = 80
  const scrollToBottom = async (force = false) => {
    await nextTick()
    const el = chatScroll.value
    if (!el) return
    if (!force) {
      // Measure the live element instead of the cached ref: streaming deltas,
      // zoom and layout changes can leave the ref stale and steal the user's
      // scroll position.
      const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight <= CHAT_NEAR_BOTTOM_PX
      if (!nearBottom) {
        chatNearBottom.value = false
        return
      }
    }
    el.scrollTop = el.scrollHeight
    chatNearBottom.value = true
  }

  const triggerFileInput = () => { fileInputRef.value?.click() }

  const pendingTextBytes = () => pendingTextFiles.value.reduce(
    (total: number, file) => total + (file.size ?? (file.content || '').length), 0,
  )
  const pendingImageBytes = () => pendingImages.value.reduce(
    (total: number, image) => total + (image.size ?? Math.floor((image.data || '').length * 3 / 4)), 0,
  )

  const onFileChange = async (e: Event) => {
    const input = e.target as HTMLInputElement
    const files = Array.from(input.files || [])
    for (const file of files) {
      const current = pendingImages.value.length + pendingTextFiles.value.length
      const countError = attachmentCountError(current)
      if (countError) {
        ElMessage.warning(countError)
        break
      }
      if (file.type.startsWith('image/')) {
        try {
          const image = await prepareImage(file)
          const totalError = attachmentTotalError(
            pendingTextBytes(), pendingImageBytes() + (image.size ?? 0),
          )
          if (totalError) {
            ElMessage.warning(totalError)
            continue
          }
          pendingImages.value.push(image)
        } catch (err) {
          ElMessage.warning((err as Error)?.message || `Cannot read image ${file.name}`)
        }
      } else {
        const error = textFileError(file)
        if (error) {
          ElMessage.warning(error)
          continue
        }
        const totalError = attachmentTotalError(pendingTextBytes() + file.size, pendingImageBytes())
        if (totalError) {
          ElMessage.warning(totalError)
          continue
        }
        try {
          const content = await file.text()
          pendingTextFiles.value.push({ name: file.name, content, size: file.size })
        } catch (err) {
          ElMessage.warning(`Cannot read file ${file.name}`)
        }
      }
    }
    input.value = ''
  }

  const removeImage = (idx: number) => { pendingImages.value.splice(idx, 1) }
  const removeTextFile = (idx: number) => { pendingTextFiles.value.splice(idx, 1) }

  const formatFileName = (name: string) => {
    if (!name) return ''
    const dot = name.lastIndexOf('.')
    const ext = dot > 0 ? name.slice(dot) : ''
    const base = dot > 0 ? name.slice(0, dot) : name
    if (!ext || base.length <= 6) return name
    return base.slice(0, 6) + '…' + ext
  }

  const copyMessage = async (msg: { content?: string }) => {
    try {
      await navigator.clipboard.writeText(msg.content || '')
      ElMessage.success('Copied')
    } catch (e) {
      ElMessage.warning('Copy failed')
    }
  }

  return {
    copyMessage, formatFileName, onFileChange, removeImage, removeTextFile, scrollToBottom,
    triggerFileInput
  }
}
