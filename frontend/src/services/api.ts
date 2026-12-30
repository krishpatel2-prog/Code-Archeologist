import type {
  AnalyzeResponse,
  AskResponse,
  ImpactResponse,
  StatusResponse,
  WikiResponse,
} from '../types/api'

export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000'

export type UploadedRepoFile = {
  file: File
  relativePath: string
}

export interface UploadProgress {
  phase: 'preparing' | 'uploading' | 'starting'
  processed: number
  total: number
}

export interface UploadOptions {
  onProgress?: (progress: UploadProgress) => void
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers ?? {})
  if (!(init?.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers,
  })

  if (!response.ok) {
    const text = await response.text()
    try {
      const payload = JSON.parse(text) as { detail?: unknown }
      if (typeof payload.detail === 'string') {
        throw new Error(payload.detail)
      }
    } catch (err) {
      if (err instanceof Error && err.name !== 'SyntaxError') {
        throw err
      }
    }
    throw new Error(text || `Request failed: ${response.status}`)
  }

  return response.json() as Promise<T>
}

export async function analyzeRepository(repoPath: string): Promise<AnalyzeResponse> {
  return request('/analyze', {
    method: 'POST',
    body: JSON.stringify({ repo_path: repoPath }),
  })
}

export async function analyzeUploadedRepository(
  repoPath: string,
  files: UploadedRepoFile[],
  options: UploadOptions = {},
): Promise<AnalyzeResponse> {
  const formData = new FormData()
  formData.append('repo_path', repoPath)
  options.onProgress?.({ phase: 'preparing', processed: 0, total: files.length })

  for (let index = 0; index < files.length; index += 1) {
    const { file, relativePath } = files[index]
    formData.append('files', file)
    formData.append('relative_paths', relativePath)
    if (index % 1000 === 0) {
      options.onProgress?.({ phase: 'preparing', processed: index + 1, total: files.length })
      await yieldToBrowser()
    }
  }

  options.onProgress?.({ phase: 'uploading', processed: 0, total: 1 })

  const response = await uploadFormData<AnalyzeResponse>('/analyze-upload', formData, (loaded, total) => {
    options.onProgress?.({
      phase: 'uploading',
      processed: loaded,
      total: total || loaded || 1,
    })
  })
  options.onProgress?.({ phase: 'starting', processed: files.length, total: files.length })
  return response
}

export async function getAnalysisStatus(jobId: string): Promise<StatusResponse> {
  const payload = await request<Record<string, unknown>>(`/status/${jobId}`)
  const rawStatus = payload.status
  const backendError = typeof payload.error === 'string' ? payload.error : undefined

  if (backendError && !rawStatus) {
    if (backendError.toLowerCase() === 'job not found') {
      return {
        status: 'failed',
        error: 'Analysis session expired after backend restart. Please run analysis again.',
      }
    }
    throw new Error(backendError)
  }

  if (typeof rawStatus !== 'string') {
    throw new Error('Invalid status payload.')
  }

  const meta = {
    repo_name: typeof payload.repo_name === 'string' ? payload.repo_name : undefined,
    stage: typeof payload.stage === 'string' ? payload.stage : undefined,
    progress: typeof payload.progress === 'number' ? payload.progress : undefined,
    files_processed:
      typeof payload.files_processed === 'number' ? payload.files_processed : undefined,
    total_files: typeof payload.total_files === 'number' ? payload.total_files : undefined,
  }
  const normalized = rawStatus.toLowerCase()
  if (normalized === 'processing') {
    return {
      status: 'running',
      repo_name: meta.repo_name,
      stage: meta.stage,
      progress: meta.progress,
      files_processed: meta.files_processed,
      total_files: meta.total_files,
    }
  }
  if (normalized === 'queued') return { status: 'pending', ...meta }
  if (normalized === 'pending') return { status: 'pending', ...meta }
  if (normalized === 'running') return { status: 'running', ...meta }
  if (normalized === 'completed') return { status: 'completed', ...meta }
  if (normalized === 'failed') return { status: 'failed', error: backendError, ...meta }

  throw new Error(`Invalid status payload: ${rawStatus}`)
}

export async function getWiki(jobId: string): Promise<WikiResponse> {
  return request(`/wiki/${jobId}`)
}

export async function askQuestion(jobId: string, question: string): Promise<AskResponse> {
  return request(`/ask/${jobId}`, {
    method: 'POST',
    body: JSON.stringify({ question }),
  })
}

export async function getImpactAnalysis(
  jobId: string,
  targetFile: string,
): Promise<ImpactResponse> {
  const payload = await request<Record<string, unknown>>(`/impact/${jobId}`, {
    method: 'POST',
    body: JSON.stringify({ target_file: targetFile }),
  })

  if (typeof payload.error === 'string') {
    throw new Error(payload.error)
  }

  const direct = Array.isArray(payload.direct_dependents)
    ? payload.direct_dependents.filter((item): item is string => typeof item === 'string')
    : null
  const indirect = Array.isArray(payload.indirect_dependents)
    ? payload.indirect_dependents.filter((item): item is string => typeof item === 'string')
    : null
  const radius =
    typeof payload.total_impact_radius === 'number' ? payload.total_impact_radius : null

  if (!direct || !indirect || radius === null) {
    throw new Error('Invalid impact response payload.')
  }

  return {
    direct_dependents: direct,
    indirect_dependents: indirect,
    total_impact_radius: radius,
  }
}

function yieldToBrowser(): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, 0)
  })
}

function uploadFormData<T>(
  path: string,
  formData: FormData,
  onUploadProgress: (loaded: number, total: number) => void,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${API_BASE_URL}${path}`)

    xhr.upload.onprogress = (event) => {
      onUploadProgress(event.loaded, event.lengthComputable ? event.total : 0)
    }

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as T)
        } catch {
          reject(new Error('Invalid upload response payload.'))
        }
        return
      }

      try {
        const payload = JSON.parse(xhr.responseText) as { detail?: unknown }
        if (typeof payload.detail === 'string') {
          reject(new Error(payload.detail))
          return
        }
      } catch {
        // Fall through to generic response text error.
      }
      reject(new Error(xhr.responseText || `Request failed: ${xhr.status}`))
    }

    xhr.onerror = () => reject(new Error('Upload failed. Check backend availability and retry.'))
    xhr.onabort = () => reject(new Error('Upload was cancelled.'))
    xhr.send(formData)
  })
}
