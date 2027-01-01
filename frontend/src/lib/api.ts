import type {
  AppsHubOverviewResponse,
  ArchiveGuideListResponse,
  ArchiveGuideRecord,
  AttentionEventRequest,
  AttentionEventResponse,
  ComputeConsoleState,
  ComputeJobReleaseRequest,
  ComputeJobReleaseResponse,
  DeepSeekTestRequest,
  DeepSeekTestResponse,
  FileDecisionRequest,
  FileDecisionResponse,
  FileRecord,
  FolderFootprintResponse,
  FolderTreeResponse,
  GraphResponse,
  GuideSaveRequest,
  HealthResponse,
  HygieneResponse,
  HygieneSeverity,
  IndexCoverage,
  IndexStatusResponse,
  IndexTriggerRequest,
  IndexTriggerResponse,
  LiveSessionsResponse,
  MediaAssetRecord,
  MediaListResponse,
  OnboardingBrowseFolderResponse,
  OnboardingConfigureRequest,
  OnboardingConfigureResponse,
  OnboardingDiscoverResponse,
  OnboardingPromptResult,
  OnboardingStatusResponse,
  OpenActionRequest,
  OpenActionResponse,
  OverviewResponse,
  PaperLibraryStatusResponse,
  PaperMaintainRequest,
  PaperMaintainTriggerResponse,
  ProjectActionRequest,
  ProjectActionResponse,
  ProjectDetailResponse,
  ProjectEntriesResponse,
  ProjectEntryAgentPromptResponse,
  ProjectEntryMergeRequest,
  ProjectEntryPatchRequest,
  ProjectEntryRecord,
  ProjectEntryUpsertRequest,
  ProjectFilesResponse,
  ProjectFilesTab,
  ProjectListResponse,
  ProjectWebAppsResponse,
  QuoteToAgentRequest,
  QuoteToAgentResponse,
  SearchModality,
  SearchResponse,
  SessionListResponse,
  SessionLocateResponse,
  SessionTimelineResponse,
  SettingsPublicResponse,
  SettingsUpdateRequest,
  SiliconFlowTestRequest,
  SiliconFlowTestResponse,
  SlidesResponse,
  WebAppCurationPatchRequest,
  WebAppCurationPatchResponse,
  WebAppSyncResponse,
  WorkspaceCreateRequest,
  WorkspaceListResponse,
  WorkspaceRecord,
} from "../types/atlas";

import type {
  FilePeekResponse,
  OrganicMediaResponse,
  OrganicSignalId,
  OrganicSlidesResponse,
  ProjectStructureResponse,
} from "../types/ui";

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    sp.set(key, String(value));
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : "";
}

async function requestJson<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const res = await fetch(path, {
    ...options,
    headers: {
      Accept: "application/json",
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers ?? {}),
    },
  });

  if (!res.ok) {
    let detail = res.statusText;
    try {
      const payload = (await res.json()) as { detail?: string; message?: string };
      if (typeof payload.detail === "string") detail = payload.detail;
      else if (typeof payload.message === "string") detail = payload.message;
    } catch {
      try {
        const text = await res.text();
        if (text) detail = text.slice(0, 240);
      } catch {
        // Ignore
      }
    }
    throw new ApiError(res.status, detail);
  }

  return (await res.json()) as T;
}

export const atlasApi = {
  getHealth: () => requestJson<HealthResponse>("/api/health"),

  getOverview: (params?: {
    domain?: "research" | "general" | "all";
    group_id?: string;
    limit_active?: number;
    limit_resurf?: number;
  }) =>
    requestJson<OverviewResponse>(
      `/api/overview${buildQuery({
        domain: params?.domain ?? "research",
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
        limit_active: params?.limit_active ?? 12,
        limit_resurf: params?.limit_resurf ?? 4,
      })}`
    ),

  getProjects: (params?: {
    workspace_id?: string;
    status?: string;
    domain?: "research" | "general" | "all";
    group_id?: string;
    parent_id?: string;
    sort?: "s_main" | "s_resurf" | "last_activity" | "size";
  }) =>
    requestJson<ProjectListResponse>(
      `/api/projects${buildQuery({
        workspace_id: params?.workspace_id,
        status: params?.status,
        domain: params?.domain ?? "research",
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
        parent_id: params?.parent_id,
        sort: params?.sort ?? "s_main",
      })}`
    ),

  getProjectDetail: (projectId: string) =>
    requestJson<ProjectDetailResponse>(
      `/api/projects/${encodeURIComponent(projectId)}`
    ),

  getProjectFiles: (
    projectId: string,
    params?: {
      tab?: ProjectFilesTab;
      subproject_id?: string | null;
      limit?: number;
      offset?: number;
      highlight_file_id?: string | null;
    }
  ) =>
    requestJson<ProjectFilesResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/files${buildQuery({
        tab: params?.tab ?? "adopted",
        subproject_id: params?.subproject_id ?? undefined,
        limit: params?.limit ?? 30,
        offset: params?.offset ?? 0,
        highlight_file_id: params?.highlight_file_id ?? undefined,
      })}`
    ),

  getFilePeek: (fileId: string, q?: string | null, signal?: AbortSignal) =>
    requestJson<FilePeekResponse>(
      `/api/files/${encodeURIComponent(fileId)}/peek${buildQuery({
        q: q?.trim() || undefined,
      })}`,
      { signal }
    ),

  getFilePeekByPath: (
    params: { rel_path?: string | null; abs_path?: string | null; q?: string | null },
    signal?: AbortSignal
  ) =>
    requestJson<FilePeekResponse>(
      `/api/files/peek-by-path${buildQuery({
        rel_path: params.rel_path?.trim() || undefined,
        abs_path: params.abs_path?.trim() || undefined,
        q: params.q?.trim() || undefined,
      })}`,
      { signal }
    ),

  getProjectStructure: (
    projectId: string,
    targetFileId?: string | null,
    signal?: AbortSignal
  ) =>
    requestJson<ProjectStructureResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/structure${buildQuery({
        target_file_id: targetFileId ?? undefined,
      })}`,
      { signal }
    ),

  getProjectEntries: (
    projectId: string,
    opts?: { include_archived?: boolean },
    signal?: AbortSignal
  ) =>
    requestJson<ProjectEntriesResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/entries${buildQuery({
        include_archived: opts?.include_archived ? true : undefined,
      })}`,
      { signal }
    ),

  upsertProjectEntry: (projectId: string, body: ProjectEntryUpsertRequest) =>
    requestJson<{ ok?: boolean; entry?: ProjectEntryRecord; entries?: ProjectEntryRecord[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/entries`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  patchProjectEntry: (
    projectId: string,
    entryId: string,
    body: ProjectEntryPatchRequest
  ) =>
    requestJson<{ ok?: boolean; entry?: ProjectEntryRecord }>(
      `/api/projects/${encodeURIComponent(projectId)}/entries/${encodeURIComponent(entryId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(body),
      }
    ),

  mergeProjectEntries: (projectId: string, body: ProjectEntryMergeRequest) =>
    requestJson<{ ok?: boolean; entry?: ProjectEntryRecord; entries?: ProjectEntryRecord[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/entries/merge`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  resetProjectEntry: (projectId: string, entryId: string) =>
    requestJson<{ ok?: boolean; entry?: ProjectEntryRecord }>(
      `/api/projects/${encodeURIComponent(projectId)}/entries/${encodeURIComponent(entryId)}/reset`,
      {
        method: "POST",
      }
    ),

  getProjectEntriesAgentPrompt: (projectId: string) =>
    requestJson<ProjectEntryAgentPromptResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/entries/agent-prompt`
    ),

  getFileStructure: (fileId: string, signal?: AbortSignal) =>
    requestJson<ProjectStructureResponse>(
      `/api/files/${encodeURIComponent(fileId)}/structure`,
      { signal }
    ),

  getMediaById: (mediaId: string) =>
    requestJson<MediaAssetRecord>(`/api/media/${encodeURIComponent(mediaId)}`),

  getFileById: (fileId: string) =>
    requestJson<FileRecord>(`/api/files/${encodeURIComponent(fileId)}`),

  postFileDecision: (fileId: string, body: FileDecisionRequest) =>
    requestJson<FileDecisionResponse>(
      `/api/files/${encodeURIComponent(fileId)}/decision`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  postAttentionEvent: (body: AttentionEventRequest) =>
    requestJson<AttentionEventResponse>("/api/attention", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getIndexCoverage: () => requestJson<IndexCoverage>("/api/index/coverage"),

  postProjectAction: (projectId: string, body: ProjectActionRequest) =>
    requestJson<ProjectActionResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/action`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  getFolderTree: (params?: {
    workspace_id?: string;
    path?: string;
    depth?: number;
    include_excluded?: boolean;
    files_offset?: number;
    files_limit?: number;
  }) =>
    requestJson<FolderTreeResponse>(
      `/api/folders/tree${buildQuery({
        workspace_id: params?.workspace_id || undefined,
        path: params?.path ?? "",
        depth: params?.depth ?? 2,
        include_excluded: params?.include_excluded ?? false,
        files_offset: params?.files_offset,
        files_limit: params?.files_limit,
      })}`
    ),

  getFolderFootprint: (params?: {
    workspace_id?: string;
    max_depth?: number;
  }) =>
    requestJson<FolderFootprintResponse>(
      `/api/folders/footprint${buildQuery({
        workspace_id: params?.workspace_id || undefined,
        max_depth: params?.max_depth ?? 3,
      })}`
    ),

  getGraph: (params?: {
    project_id?: string;
    hops?: number;
    include_files?: boolean;
    include_sessions?: boolean;
    domain?: "research" | "general" | "all";
    group_id?: string;
    limit_nodes?: number;
  }) =>
    requestJson<GraphResponse>(
      `/api/graph${buildQuery({
        project_id: params?.project_id,
        hops: params?.hops ?? 1,
        include_files: params?.include_files ?? false,
        include_sessions: params?.include_sessions ?? true,
        domain: params?.domain ?? "research",
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
        limit_nodes: params?.limit_nodes ?? 120,
      })}`
    ),

  search: (
    params: {
      q: string;
      mode?: "local" | "deepseek";
      modality?: SearchModality;
      project_id?: string;
      workspace_id?: string;
      domain?: "research" | "general" | "all";
      group_id?: string;
      limit?: number;
      deepseek_model?: string;
    },
    signal?: AbortSignal
  ) =>
    requestJson<SearchResponse>(
      `/api/search${buildQuery({
        q: params.q,
        mode: params.mode ?? "local",
        modality: params.modality ?? "all",
        project_id: params.project_id,
        workspace_id: params.workspace_id,
        domain: params.domain ?? "research",
        group_id: params.group_id && params.group_id !== "all" ? params.group_id : undefined,
        limit: params.limit ?? 20,
        deepseek_model: params.deepseek_model,
      })}`,
      { signal }
    ),

  getMedia: (
    params?: {
      q?: string;
      modality?: string;
      project_id?: string;
      domain?: "research" | "general" | "all";
      group_id?: string;
      has_caption?: boolean;
      limit?: number;
      offset?: number;
    },
    signal?: AbortSignal
  ) =>
    requestJson<MediaListResponse>(
      `/api/media${buildQuery({
        q: params?.q,
        modality: params?.modality ?? "all",
        project_id: params?.project_id,
        domain: params?.domain,
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
        has_caption: params?.has_caption ? true : undefined,
        limit: params?.limit ?? 48,
        offset: params?.offset ?? 0,
      })}`,
      { signal }
    ),

  getOrganicMedia: (
    params?: {
      project_id?: string;
      include_children?: boolean;
      q?: string;
      signal?: OrganicSignalId;
      modality?: string;
      domain?: "research" | "general" | "all";
      group_id?: string;
      has_caption?: boolean;
      limit_fovs?: number;
      offset?: number;
    },
    abortSignal?: AbortSignal
  ) =>
    requestJson<OrganicMediaResponse>(
      `/api/media/organic${buildQuery({
        project_id: params?.project_id,
        include_children: params?.include_children ?? true,
        q: params?.q,
        signal: params?.signal ?? "all",
        modality: params?.modality ?? "all",
        domain: params?.domain,
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
        has_caption: params?.has_caption ? true : undefined,
        limit_fovs: params?.limit_fovs ?? 90,
        offset: params?.offset ?? 0,
      })}`,
      { signal: abortSignal }
    ),

  getSlides: (fileId: string) =>
    requestJson<SlidesResponse>(`/api/slides/${encodeURIComponent(fileId)}`),

  getOrganicSlides: (
    params?: {
      project_id?: string;
      include_children?: boolean;
      q?: string;
      domain?: "research" | "general" | "all";
      group_id?: string;
      include_scratch?: boolean;
      limit?: number;
    },
    abortSignal?: AbortSignal
  ) =>
    requestJson<OrganicSlidesResponse>(
      `/api/slides/organic${buildQuery({
        project_id: params?.project_id,
        include_children: params?.include_children ?? true,
        q: params?.q,
        domain: params?.domain,
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
        include_scratch: params?.include_scratch ?? false,
        limit: params?.limit ?? 60,
      })}`,
      { signal: abortSignal }
    ),

  getSessions: (params?: {
    agent?: "all" | "antigravity" | "antigravity_cli" | "codex";
    project_id?: string;
    domain?: "research" | "general" | "all";
    group_id?: string;
    q?: string;
    limit?: number;
    offset?: number;
  }) =>
    requestJson<SessionListResponse>(
      `/api/sessions${buildQuery({
        agent: params?.agent ?? "all",
        project_id: params?.project_id,
        domain: params?.domain ?? "research",
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
        q: params?.q,
        limit: params?.limit ?? 60,
        offset: params?.offset ?? 0,
      })}`
    ),

  getSessionTimeline: (
    sessionId: string,
    params?: {
      around?: number | null;
      window?: number;
      include_full_turns?: boolean;
    }
  ) =>
    requestJson<SessionTimelineResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/timeline${buildQuery({
        around: params?.around ?? undefined,
        window: params?.window ?? 8,
        include_full_turns: params?.include_full_turns ?? true,
      })}`
    ),

  locateSessions: (
    params: {
      q: string;
      agent?: "all" | "antigravity" | "codex";
      project_id?: string;
      domain?: "research" | "general" | "all";
      group_id?: string;
      limit?: number;
    },
    signal?: AbortSignal
  ) =>
    requestJson<SessionLocateResponse>(
      `/api/sessions/locate${buildQuery({
        q: params.q,
        agent: params.agent ?? "all",
        project_id: params.project_id,
        domain: params.domain ?? "research",
        group_id: params.group_id && params.group_id !== "all" ? params.group_id : undefined,
        limit: params.limit ?? 15,
      })}`,
      { signal }
    ),

  getHygiene: (params?: {
    workspace_id?: string;
    group_id?: string;
    severity?: "all" | HygieneSeverity;
    finding_type?: string;
    include_dismissed?: boolean;
  }) =>
    requestJson<HygieneResponse>(
      `/api/hygiene${buildQuery({
        workspace_id: params?.workspace_id,
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
        severity: params?.severity ?? "all",
        finding_type: params?.finding_type,
        include_dismissed: params?.include_dismissed ?? false,
      })}`
    ),

  getWorkspaces: () => requestJson<WorkspaceListResponse>("/api/workspaces"),

  createWorkspace: (body: WorkspaceCreateRequest) =>
    requestJson<WorkspaceRecord>("/api/workspaces", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getSettings: () => requestJson<SettingsPublicResponse>("/api/settings"),

  updateSettings: async (body: SettingsUpdateRequest) => {
    try {
      return await requestJson<SettingsPublicResponse>("/api/settings", {
        method: "PATCH",
        body: JSON.stringify(body),
      });
    } catch (err) {
      if (err instanceof ApiError && err.status === 405) {
        return requestJson<SettingsPublicResponse>("/api/settings", {
          method: "POST",
          body: JSON.stringify(body),
        });
      }
      throw err;
    }
  },

  getOnboardingStatus: () =>
    requestJson<OnboardingStatusResponse>("/api/onboarding/status"),

  discoverOnboarding: () =>
    requestJson<OnboardingDiscoverResponse>("/api/onboarding/discover"),

  browseOnboardingFolder: (initialDir?: string) =>
    requestJson<OnboardingBrowseFolderResponse>("/api/onboarding/browse-folder", {
      method: "POST",
      body: JSON.stringify(initialDir ? { initial_dir: initialDir } : {}),
    }),

  configureOnboarding: (body: OnboardingConfigureRequest) =>
    requestJson<OnboardingConfigureResponse>("/api/onboarding/configure", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  generateOnboardingPrompt: (body: OnboardingConfigureRequest) =>
    requestJson<OnboardingPromptResult>("/api/onboarding/generate-prompt", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  testDeepSeek: (body: DeepSeekTestRequest) =>
    requestJson<DeepSeekTestResponse>("/api/settings/test-deepseek", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getPaperStatus: () => requestJson<PaperLibraryStatusResponse>("/api/papers/status"),

  testSiliconFlow: (body: SiliconFlowTestRequest) =>
    requestJson<SiliconFlowTestResponse>("/api/papers/test-siliconflow", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  triggerPaperMaintain: (body: PaperMaintainRequest) =>
    requestJson<PaperMaintainTriggerResponse>("/api/papers/maintain", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getGuides: (params?: {
    q?: string;
    category?: string;
    project_id?: string;
    session_id?: string;
    include_content?: boolean;
    limit?: number;
  }) =>
    requestJson<ArchiveGuideListResponse>(
      `/api/guides${buildQuery({
        q: params?.q,
        category: params?.category,
        project_id: params?.project_id,
        session_id: params?.session_id,
        include_content: params?.include_content ? true : undefined,
        limit: params?.limit ?? 30,
      })}`
    ),

  saveGuide: (body: GuideSaveRequest) =>
    requestJson<{ ok: boolean; guide: ArchiveGuideRecord }>("/api/guides", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  syncGuides: () =>
    requestJson<{ ok: boolean; synced: number; removed: number }>("/api/guides/sync", {
      method: "POST",
    }),

  deleteGuide: (guideId: string) =>
    requestJson<{ ok: boolean; guide_id: string }>(
      `/api/guides/${encodeURIComponent(guideId)}`,
      { method: "DELETE" }
    ),

  getAppsOverview: (params?: { include_hidden?: boolean; group_id?: string }) =>
    requestJson<AppsHubOverviewResponse>(
      `/api/apps/overview${buildQuery({
        include_hidden: params?.include_hidden ? true : undefined,
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
      })}`
    ),

  getAppsWeb: (params?: {
    project_id?: string;
    workspace_id?: string;
    group_id?: string;
    q?: string;
    tag?: string;
    source_origin?: string;
    include_hidden?: boolean;
    limit?: number;
  }) =>
    requestJson<ProjectWebAppsResponse>(
      `/api/apps/web${buildQuery({
        project_id: params?.project_id,
        workspace_id: params?.workspace_id,
        group_id: params?.group_id && params.group_id !== "all" ? params.group_id : undefined,
        q: params?.q,
        tag: params?.tag,
        source_origin: params?.source_origin,
        include_hidden: params?.include_hidden ? true : undefined,
        limit: params?.limit ?? 200,
      })}`
    ),

  syncAppsWeb: (body?: { force_previews?: boolean }) =>
    requestJson<WebAppSyncResponse>("/api/apps/web/sync", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),

  patchAppWeb: (appId: string, body: WebAppCurationPatchRequest) =>
    requestJson<WebAppCurationPatchResponse>(
      `/api/apps/web/${encodeURIComponent(appId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(body),
      }
    ),

  getAppsCompute: () => requestJson<ComputeConsoleState>("/api/apps/compute"),

  getComputeOverview: () => requestJson<ComputeConsoleState>("/api/compute/overview"),

  releaseComputeJob: (jobId: string, body?: ComputeJobReleaseRequest) =>
    requestJson<ComputeJobReleaseResponse>(
      `/api/compute/jobs/${encodeURIComponent(jobId)}/release`,
      {
        method: "POST",
        body: JSON.stringify(body ?? { status: "cancelled" }),
      }
    ),

  getComputeDoc: (path: string) =>
    requestJson<{ ok: boolean; name: string; path: string; ext: string; content: string }>(
      `/api/apps/compute/doc${buildQuery({ path })}`
    ),

  getLiveSessions: (params?: { domain?: "research" | "all"; limit?: number }) =>
    requestJson<LiveSessionsResponse>(
      `/api/apps/sessions/live${buildQuery({
        domain: params?.domain ?? "all",
        limit: params?.limit ?? 24,
      })}`
    ),

  triggerIndex: (body: IndexTriggerRequest) =>
    requestJson<IndexTriggerResponse>("/api/index/trigger", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getIndexStatus: () => requestJson<IndexStatusResponse>("/api/index/status"),

  openAction: (body: OpenActionRequest) =>
    requestJson<OpenActionResponse>("/api/actions/open", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  quoteToAgent: (body: QuoteToAgentRequest) =>
    requestJson<QuoteToAgentResponse>("/api/actions/quote-to-agent", {
      method: "POST",
      body: JSON.stringify(body),
    }),
};
