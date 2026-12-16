/**
 * chattyApi.ts
 * Axios instance for the Atlas Web API (port 8016).
 * Automatically attaches the X-API-Key header from localStorage.
 */
import axios from 'axios';

// Relative to the current origin — nginx (prod) or the Vite dev-server proxy (dev)
// forwards /api/chatty/* to the chatty-web-server. Routes below already include
// the /api/chatty prefix, so this stays empty rather than duplicating it.
export const CHATTY_API_BASE = '';
export const WS_CHAT_URL = `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}/api/chatty/chat`;
export const API_KEY_STORAGE = 'chatty_api_key';

export function getStoredApiKey(): string {
  return localStorage.getItem(API_KEY_STORAGE) ?? '';
}

export function setStoredApiKey(key: string): void {
  localStorage.setItem(API_KEY_STORAGE, key);
}

export function clearStoredApiKey(): void {
  localStorage.removeItem(API_KEY_STORAGE);
}

const chattyApi = axios.create({
  baseURL: CHATTY_API_BASE,
});

chattyApi.interceptors.request.use((config) => {
  const key = getStoredApiKey();
  if (key) {
    config.headers['X-API-Key'] = key;
  }
  return config;
});

/**
 * The stored key/session was rejected (expired session, signed out from
 * another device, or a bare key from outside once 2FA is on): forget it and
 * reload, which lands on the login screen. Shared by both API clients.
 */
export function handleUnauthorized(): void {
  if (!getStoredApiKey()) return;
  clearStoredApiKey();
  window.location.reload();
}

chattyApi.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error?.response?.status === 401) handleUnauthorized();
    return Promise.reject(error);
  },
);

// ── Notes ────────────────────────────────────────────────────────────────────
export interface ChattyNote {
  id: string;
  content: string;
  created_at: string;
  user_id: string;
}

export const fetchChattyNotes = async (): Promise<ChattyNote[]> => {
  const res = await chattyApi.get<ChattyNote[]>('/api/chatty/notes');
  return res.data;
};

export const createChattyNote = async (content: string): Promise<ChattyNote> => {
  const res = await chattyApi.post<ChattyNote>('/api/chatty/notes', { content });
  return res.data;
};

export const updateChattyNote = async (id: string, content: string): Promise<ChattyNote> => {
  const res = await chattyApi.put<ChattyNote>(`/api/chatty/notes/${id}`, { content });
  return res.data;
};

export const deleteChattyNote = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/notes/${id}`);
};

// ── Transcriptions ─────────────────────────────────────────────────────────────
// Raw transcriptions (e.g. iOS voice memos) awaiting/after automatic mining
// into long-term memory by the heartbeat. Separate from Notes — write-once,
// no update endpoint.
export interface ChattyTranscription {
  id: string;
  content: string;
  created_at: string;
  user_id: string;
  source: string;
  mined: boolean;
  has_audio: boolean;
  has_segments: boolean;
}

export const fetchTranscriptions = async (includeArchived = false): Promise<ChattyTranscription[]> => {
  const res = await chattyApi.get<ChattyTranscription[]>('/api/chatty/transcriptions', {
    params: { include_archived: includeArchived },
  });
  return res.data;
};

export const deleteTranscription = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/transcriptions/${id}`);
};

// Fetches the audio as a blob (via the authenticated axios instance, since a
// plain <audio src> can't attach the X-API-Key header) and hands back an
// object URL the caller must revoke when done with it.
export const fetchTranscriptionAudioUrl = async (id: string): Promise<string> => {
  const res = await chattyApi.get(`/api/chatty/transcriptions/${id}/audio`, {
    responseType: 'blob',
  });
  return URL.createObjectURL(res.data);
};

// ── Speakers (named voice roster + per-transcript labeling) ─────────────────
// Speaker identification/labeling - like tagging faces in photos, but for
// voices. A transcript's diarized segments start out tagged with generic
// ids (e.g. "SPEAKER_00"); labeling one resolves it to a real name here and
// going forward, and retroactively relabels other transcripts with the same
// voice (see also_updated_count on labelSpeaker's response).
export interface ChattySpeaker {
  id: string;
  name: string;
  created_at: string;
  updated_at: string;
  num_samples: number;
  sample_transcription_id: string | null;
  sample_start: number | null;
  sample_end: number | null;
}

export interface TranscriptSegment {
  start: number | null;
  end: number | null;
  local_speaker: string | null;
  speaker_name: string | null;
  text: string;
}

export const fetchSpeakers = async (): Promise<ChattySpeaker[]> => {
  const res = await chattyApi.get<ChattySpeaker[]>('/api/chatty/speakers');
  return res.data;
};

export const renameSpeaker = async (id: string, name: string): Promise<ChattySpeaker> => {
  const res = await chattyApi.put<ChattySpeaker>(`/api/chatty/speakers/${id}`, { name });
  return res.data;
};

export const deleteSpeaker = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/speakers/${id}`);
};

export const fetchTranscriptionSegments = async (id: string): Promise<TranscriptSegment[]> => {
  const res = await chattyApi.get<{ segments: TranscriptSegment[] }>(`/api/chatty/transcriptions/${id}/segments`);
  return res.data.segments;
};

export const labelSpeaker = async (
  transcriptionId: string,
  localSpeaker: string,
  opts: { name?: string; speakerId?: string },
): Promise<{ speaker: ChattySpeaker; also_updated_count: number }> => {
  const res = await chattyApi.post(`/api/chatty/transcriptions/${transcriptionId}/label`, {
    local_speaker: localSpeaker,
    name: opts.name,
    speaker_id: opts.speakerId,
  });
  return res.data;
};

// Manually sweeps every transcript's unmatched speaker embeddings against
// the full roster right now, rather than waiting for the next label action
// to trigger it as a side effect - e.g. after loosening SPEAKER_MATCH_THRESHOLD.
export const rescanSpeakers = async (): Promise<{ updated_count: number }> => {
  const res = await chattyApi.post('/api/chatty/speakers/rescan');
  return res.data;
};

// ── Watchlist ────────────────────────────────────────────────────────────────
export type WatchTopicKind = 'news' | 'stock' | 'github';

export interface ChattyWatchTopic {
  id: string;
  topic: string;
  kind: WatchTopicKind;
  user_id: string;
  created_at: string;
  last_run_at: string | null;
  seen_urls: string[];
}

export const fetchWatchlist = async (): Promise<ChattyWatchTopic[]> => {
  const res = await chattyApi.get<ChattyWatchTopic[]>('/api/chatty/watchlist');
  return res.data;
};

export const createWatchTopic = async (topic: string, kind: WatchTopicKind = 'news'): Promise<ChattyWatchTopic> => {
  const res = await chattyApi.post<ChattyWatchTopic>('/api/chatty/watchlist', { topic, kind });
  return res.data;
};

export const deleteWatchTopic = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/watchlist/${id}`);
};

// ── Insights ─────────────────────────────────────────────────────────────────
export interface ChattyInsightSource {
  title: string;
  url: string;
}

export type InsightRelation = 'follows_up' | 'contradicts' | 'escalates';

export interface ChattyInsightConnection {
  prior_insight_id: string;
  relation: InsightRelation;
  note: string;
}

export interface ChattyInsight {
  id: string;
  topic: string;
  summary: string;
  sources: ChattyInsightSource[];
  created_at: string;
  user_id: string;
  // Structured fields (schema_version 2). Records written before structured
  // insights only have `summary`, so these are all optional.
  kind?: WatchTopicKind;
  significance?: number;
  headline?: string;
  what_happened?: string;
  why_it_matters?: string;
  what_to_watch?: string[];
  entities?: string[];
  connection?: ChattyInsightConnection | null;
  schema_version?: number;
  // True for one-off search results, which are kept out of the curated feed
  // unless explicitly asked for.
  ad_hoc?: boolean;
}

export const fetchInsights = async (
  limit = 50,
  minSignificance = 1,
  includeAdHoc = false,
): Promise<ChattyInsight[]> => {
  const res = await chattyApi.get<ChattyInsight[]>('/api/chatty/insights', {
    params: { limit, min_significance: minSignificance, include_ad_hoc: includeAdHoc },
  });
  return res.data;
};

export const deleteInsight = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/insights/${id}`);
};

// ── Global Watch ─────────────────────────────────────────────────────────────
// Aggregated situational-awareness feed. Groups the watchlist's latest
// insights into geopolitical, infrastructure, and general buckets.

export type GlobalWatchCategory = 'geopolitical' | 'infrastructure' | 'general';

export interface GlobalWatchTile {
  id: string;
  topic: string;
  summary: string;
  headline?: string;
  what_happened?: string;
  why_it_matters?: string;
  significance?: number;
  created_at: string;
  category: GlobalWatchCategory;
  sources: Array<{ title: string; url: string }>;
}

export interface GlobalWatchResponse {
  categories: Record<GlobalWatchCategory, GlobalWatchTile[]>;
  total_topics: number;
  topics: ChattyWatchTopic[];
}

export const fetchGlobalWatch = async (limit?: number): Promise<GlobalWatchResponse> => {
  const params: Record<string, number> = {};
  if (limit != null) params.limit = limit;
  const res = await chattyApi.get<GlobalWatchResponse>('/api/chatty/global-watch', { params });
  return res.data;
};

// ── On-demand scans ──────────────────────────────────────────────────────────
// Insights otherwise only appear on the heartbeat's schedule. These kick off a
// background job; poll fetchScanJob until its status is terminal.

export type ScanMode = 'topic' | 'all' | 'adhoc';
export type ScanJobStatus = 'pending' | 'running' | 'done' | 'failed';

export interface ScanTarget {
  topic: string;
  kind: WatchTopicKind;
  state: string;
  insight_count: number;
  error: string | null;
}

export interface ScanJob {
  id: string;
  user_id: string;
  mode: ScanMode;
  status: ScanJobStatus;
  created_at: string;
  finished_at: string | null;
  error: string | null;
  targets: ScanTarget[];
}

export interface StartScanResponse {
  job_id: string;
  status: ScanJobStatus;
  targets: number;
}

export interface StartScanRequest {
  mode: ScanMode;
  topic_id?: string;
  topic?: string;
  kind?: WatchTopicKind;
}

export const startScan = async (req: StartScanRequest): Promise<StartScanResponse> => {
  const res = await chattyApi.post<StartScanResponse>('/api/chatty/insights/scan', req);
  return res.data;
};

export const fetchScanJob = async (jobId: string): Promise<ScanJob> => {
  const res = await chattyApi.get<ScanJob>(`/api/chatty/insights/scan/${jobId}`);
  return res.data;
};

// ── Reminders ─────────────────────────────────────────────────────────────────
export interface ChattyReminder {
  _file: string;
  [key: string]: unknown;
}

export const fetchChattyReminders = async (): Promise<ChattyReminder[]> => {
  const res = await chattyApi.get<ChattyReminder[]>('/api/chatty/reminders');
  return res.data;
};

export const deleteChattyReminder = async (filename: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/reminders/${encodeURIComponent(filename)}`);
};

// ── Memory ────────────────────────────────────────────────────────────────────
export interface ShortTermEntry {
  date: string;
  content: string;
  filename: string;
}

export interface WikiPage {
  title: string;
  type: 'entity' | 'concept';
  slug: string;
  summary: string;
  tags: string[];
  body: string;
  updated: string;
}

export interface MemoryData {
  short_term: ShortTermEntry[];
  long_term: WikiPage[];
  wiki_index: string;
  wiki_log: string;
}

export const fetchChattyMemory = async (days = 7): Promise<MemoryData> => {
  const res = await chattyApi.get<MemoryData>('/api/chatty/memory', { params: { days } });
  return res.data;
};

export const fetchWikiPage = async (type: string, slug: string): Promise<WikiPage | null> => {
  try {
    const res = await chattyApi.get<WikiPage>(
      `/api/chatty/memory/page/${encodeURIComponent(type)}/${encodeURIComponent(slug)}`,
    );
    return res.data;
  } catch (error) {
    if (axios.isAxiosError(error) && error.response?.status === 404) return null;
    throw error;
  }
};

export const searchChattyMemory = async (q: string): Promise<string> => {
  const res = await chattyApi.get<{ results: string }>('/api/chatty/memory/search', { params: { q } });
  return res.data.results;
};

export const triggerMemoryConsolidation = async (): Promise<string> => {
  const res = await chattyApi.post<{ result: string }>('/api/chatty/memory/consolidate');
  return res.data.result;
};

export interface WikiPageInput {
  title: string;
  summary: string;
  body: string;
  tags: string[];
}

export interface WikiPageCreateInput extends WikiPageInput {
  type: 'entity' | 'concept';
  slug: string;
}

export interface WikiBacklink {
  title: string;
  type: 'entity' | 'concept';
  slug: string;
  summary: string;
}

export interface WikiHealthRef {
  type: 'entity' | 'concept';
  slug: string;
  title: string;
}

export interface WikiHealthContradiction {
  page_a: WikiHealthRef;
  page_b: WikiHealthRef;
  description: string;
}

export interface WikiHealthCoverageGap {
  suggested_title: string;
  suggested_type: 'entity' | 'concept';
  description: string;
}

export interface WikiHealthDuplicateRef extends WikiHealthRef {
  summary: string;
  updated: string;
}

export interface WikiHealthDuplicate {
  page_a: WikiHealthDuplicateRef;
  page_b: WikiHealthDuplicateRef;
}

export interface WikiHealth {
  generated_at: string | null;
  total_pages: number;
  auto_fixed: { cross_references_added?: number; duplicates_merged?: number };
  orphans: WikiHealthRef[];
  contradictions: WikiHealthContradiction[];
  coverage_gaps: WikiHealthCoverageGap[];
  duplicates: WikiHealthDuplicate[];
}

export const createWikiPage = async (input: WikiPageCreateInput): Promise<WikiPage> => {
  const res = await chattyApi.post<WikiPage>('/api/chatty/memory/page', input);
  return res.data;
};

export const updateWikiPage = async (type: string, slug: string, input: WikiPageInput): Promise<WikiPage> => {
  const res = await chattyApi.put<WikiPage>(
    `/api/chatty/memory/page/${encodeURIComponent(type)}/${encodeURIComponent(slug)}`,
    input,
  );
  return res.data;
};

export const deleteWikiPage = async (type: string, slug: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/memory/page/${encodeURIComponent(type)}/${encodeURIComponent(slug)}`);
};

export interface WikiPageRef {
  type: 'entity' | 'concept';
  slug: string;
}

export const mergeWikiPages = async (keep: WikiPageRef, remove: WikiPageRef): Promise<WikiPage> => {
  const res = await chattyApi.post<WikiPage>('/api/chatty/memory/page/merge', { keep, remove });
  return res.data;
};

export const fetchWikiBacklinks = async (type: string, slug: string): Promise<WikiBacklink[]> => {
  const res = await chattyApi.get<WikiBacklink[]>(
    `/api/chatty/memory/page/${encodeURIComponent(type)}/${encodeURIComponent(slug)}/backlinks`,
  );
  return res.data;
};

export const fetchWikiHealth = async (): Promise<WikiHealth> => {
  const res = await chattyApi.get<WikiHealth>('/api/chatty/memory/health');
  return res.data;
};

export const triggerWikiLint = async (): Promise<string> => {
  const res = await chattyApi.post<{ result: string }>('/api/chatty/memory/lint');
  return res.data.result;
};

// Runs the full agent tool loop server-side (not a scripted fix) - expect
// this to take a couple of minutes, not seconds. No axios timeout is set
// on this client, so a slow response just waits rather than erroring out.
export const resolveWikiContradiction = async (
  contradiction: WikiHealthContradiction,
  guidance: string,
): Promise<string> => {
  const res = await chattyApi.post<{ result: string }>('/api/chatty/memory/health/resolve-contradiction', {
    page_a: contradiction.page_a,
    page_b: contradiction.page_b,
    description: contradiction.description,
    guidance,
  });
  return res.data.result;
};

export interface ReorganizeTargetPage {
  type: 'entity' | 'concept';
  slug: string;
  title: string;
  summary: string;
  source_pages: string[];
  already_exists: boolean;
}

export type ReorganizeStatus =
  | 'idle'
  | 'proposing'
  | 'proposed'
  | 'propose_error'
  | 'applying'
  | 'applied'
  | 'apply_error';

export interface ReorganizeState {
  status: ReorganizeStatus;
  target_pages: ReorganizeTargetPage[] | null;
  // "type/slug" keys already applied from the current proposal - accumulates
  // across multiple apply calls, so applying a subset doesn't hide the rest.
  applied_keys: string[];
  error: string | null;
  apply_result: string | null;
  updated_at: string | null;
}

// Both propose and apply run as background jobs server-side (one LLM call
// each, tens of seconds or more) - these just kick a job off or read its
// current state; the caller is free to navigate away and poll back later.
export const getReorganizeStatus = async (): Promise<ReorganizeState> => {
  const res = await chattyApi.get<ReorganizeState>('/api/chatty/memory/reorganize/status');
  return res.data;
};

export const proposeWikiReorganization = async (): Promise<ReorganizeState> => {
  const res = await chattyApi.post<ReorganizeState>('/api/chatty/memory/reorganize/propose');
  return res.data;
};

// Only ever creates/overwrites the listed target pages - never deletes
// their source pages.
export const applyWikiReorganization = async (targetPages: ReorganizeTargetPage[]): Promise<ReorganizeState> => {
  const res = await chattyApi.post<ReorganizeState>('/api/chatty/memory/reorganize/apply', {
    target_pages: targetPages,
  });
  return res.data;
};

// ── Code Browser ─────────────────────────────────────────────────────────────
export interface CodeTreeEntry {
  name: string;
  path: string;
  type: 'dir' | 'file';
  size: number | null;
}

export interface CodeTreeResponse {
  path: string;
  entries: CodeTreeEntry[];
}

export interface CodeFile {
  path: string;
  name: string;
  size: number;
  language: string;
  content: string;
}

export const fetchCodeTree = async (path = ''): Promise<CodeTreeResponse> => {
  const res = await chattyApi.get<CodeTreeResponse>('/api/chatty/code/tree', { params: { path } });
  return res.data;
};

export const fetchCodeFile = async (path: string): Promise<CodeFile> => {
  const res = await chattyApi.get<CodeFile>('/api/chatty/code/file', { params: { path } });
  return res.data;
};

// ── System ────────────────────────────────────────────────────────────────────
export interface SkillInfo {
  name: string;
  description: string;
  tool_count: number;
  tools: string[];
}

export interface Pm2Process {
  name?: string;
  status?: string;
  pid?: number;
  uptime?: number;
  restarts?: number;
  error?: string;
}

export interface SystemStatus {
  skills: SkillInfo[];
  pm2: Pm2Process[];
  web_user_id: string;
  timestamp: string;
}

export const fetchChattySystem = async (): Promise<SystemStatus> => {
  const res = await chattyApi.get<SystemStatus>('/api/chatty/system');
  return res.data;
};

// ── Integrations (Gmail) ─────────────────────────────────────────────────────
export interface GmailStatus {
  status: 'connected' | 'expired' | 'disconnected' | 'not_configured';
  reconnect_available: boolean;
}

export const fetchGmailStatus = async (): Promise<GmailStatus> => {
  const res = await chattyApi.get<GmailStatus>('/api/chatty/gmail/status');
  return res.data;
};

// Returns Google's consent-screen URL; the caller does a full-page navigation
// to it (window.location.href), not a fetch - Google's own redirect back to
// our /api/chatty/gmail/callback can't carry our X-API-Key header either, so
// that leg of the flow is a plain browser round trip, not an API call.
export const fetchGmailConnectUrl = async (): Promise<string> => {
  const res = await chattyApi.get<{ url: string }>('/api/chatty/gmail/connect-url');
  return res.data.url;
};

export const disconnectGmail = async (): Promise<GmailStatus> => {
  const res = await chattyApi.post<GmailStatus>('/api/chatty/gmail/disconnect');
  return res.data;
};

// ── Integrations (WhatsApp) ──────────────────────────────────────────────────
// No OAuth round trip here: the live session lives in the whatsapp-bridge
// Node sidecar, linked by scanning a QR code from the phone's WhatsApp app.
// The dashboard polls /status, which returns a QR data URL while a scan is
// pending, so the caller just renders it as an <img> and keeps polling.
export interface WhatsAppStatus {
  status: 'connected' | 'qr_pending' | 'disconnected' | 'unavailable';
  phone: string | null;
  qr: string | null;
}

export const fetchWhatsAppStatus = async (): Promise<WhatsAppStatus> => {
  const res = await chattyApi.get<WhatsAppStatus>('/api/chatty/whatsapp/status');
  return res.data;
};

export const disconnectWhatsApp = async (): Promise<{ status: string }> => {
  const res = await chattyApi.post<{ status: string }>('/api/chatty/whatsapp/disconnect');
  return res.data;
};

export interface WhatsAppChat {
  jid: string;
  name: string | null;
  unread_count: number;
  last_message: string | null;
  last_message_ts: string | null;
  managed: boolean;
}

// direction 'auto' = sent unsupervised by the heartbeat's managed-chat
// auto-reply step (src/managers/heartbeat_manager.py), vs 'out' = sent by
// the user themselves from the compose box below.
export interface WhatsAppMessage {
  jid: string;
  contact_name: string | null;
  direction: 'in' | 'out' | 'auto';
  message: string;
  timestamp: string;
}

export const fetchWhatsAppChats = async (): Promise<WhatsAppChat[]> => {
  const res = await chattyApi.get<{ chats: WhatsAppChat[] }>('/api/chatty/whatsapp/chats');
  return res.data.chats;
};

export const fetchWhatsAppThread = async (jid: string): Promise<WhatsAppMessage[]> => {
  const res = await chattyApi.get<{ messages: WhatsAppMessage[] }>(
    `/api/chatty/whatsapp/chats/${encodeURIComponent(jid)}/messages`,
  );
  return res.data.messages;
};

export const sendWhatsAppChatMessage = async (jid: string, message: string): Promise<void> => {
  await chattyApi.post(`/api/chatty/whatsapp/chats/${encodeURIComponent(jid)}/send`, { message });
};

export const markWhatsAppChatRead = async (jid: string): Promise<void> => {
  await chattyApi.post(`/api/chatty/whatsapp/chats/${encodeURIComponent(jid)}/read`);
};

export const setWhatsAppChatManaged = async (
  jid: string, name: string | null, instructions: string,
): Promise<void> => {
  await chattyApi.post(`/api/chatty/whatsapp/chats/${encodeURIComponent(jid)}/managed`, { name, instructions });
};

export const unsetWhatsAppChatManaged = async (jid: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/whatsapp/chats/${encodeURIComponent(jid)}/managed`);
};

// ── Integrations (LinkedIn) ──────────────────────────────────────────────────
// No OAuth here either (LinkedIn doesn't grant messaging/feed/connections
// scopes to third-party apps): the user pastes a `li_at` + JSESSIONID cookie
// pair captured from their own logged-in browser session on the Settings
// page. Read-only - there's no send/post endpoint by design.
export interface LinkedInStatus {
  status: 'connected' | 'disconnected';
  name: string | null;
}

export const fetchLinkedInStatus = async (): Promise<LinkedInStatus> => {
  const res = await chattyApi.get<LinkedInStatus>('/api/chatty/linkedin/status');
  return res.data;
};

export const connectLinkedIn = async (liAt: string, jsessionid: string): Promise<LinkedInStatus> => {
  const res = await chattyApi.post<LinkedInStatus>('/api/chatty/linkedin/connect', {
    li_at: liAt,
    jsessionid,
  });
  return res.data;
};

export const disconnectLinkedIn = async (): Promise<{ status: string }> => {
  const res = await chattyApi.post<{ status: string }>('/api/chatty/linkedin/disconnect');
  return res.data;
};

export interface LinkedInConversation {
  conversation_id: string;
  participants: string[];
  last_message: string | null;
  unread_count: number;
}

export interface LinkedInMessage {
  sender: string | null;
  message: string | null;
  timestamp: number | null;
}

export interface LinkedInPost {
  author: string | null;
  text: string | null;
  posted_at: string | null;
  url: string | null;
}

export interface LinkedInConnection {
  name: string | null;
  title: string | null;
  location: string | null;
}

export const fetchLinkedInConversations = async (): Promise<LinkedInConversation[]> => {
  const res = await chattyApi.get<{ conversations: LinkedInConversation[] }>('/api/chatty/linkedin/conversations');
  return res.data.conversations;
};

export const fetchLinkedInConversationMessages = async (conversationId: string): Promise<LinkedInMessage[]> => {
  const res = await chattyApi.get<{ messages: LinkedInMessage[] }>(
    `/api/chatty/linkedin/conversations/${encodeURIComponent(conversationId)}/messages`,
  );
  return res.data.messages;
};

export const fetchLinkedInFeed = async (): Promise<LinkedInPost[]> => {
  const res = await chattyApi.get<{ posts: LinkedInPost[] }>('/api/chatty/linkedin/feed');
  return res.data.posts;
};

export const fetchLinkedInConnections = async (): Promise<LinkedInConnection[]> => {
  const res = await chattyApi.get<{ connections: LinkedInConnection[] }>('/api/chatty/linkedin/connections');
  return res.data.connections;
};

// ── Chat Sessions ──────────────────────────────────────────────────────────────
export interface ChatSession {
  id: number;
  first_ts: string;
  last_ts: string;
  message_count: number;
  summary: string;
  title: string | null;
}

export const fetchChatSessions = async (): Promise<ChatSession[]> => {
  const res = await chattyApi.get<ChatSession[]>('/api/chatty/sessions');
  return res.data;
};

export interface ChatAttachment {
  kind: 'image' | 'video';
  url: string;
}

export interface ChatMessage {
  role: 'user' | 'assistant';
  content: string;
  attachment?: ChatAttachment;
}

export const fetchSessionMessages = async (sessionId: number): Promise<ChatMessage[]> => {
  const res = await chattyApi.get<ChatMessage[]>(`/api/chatty/sessions/${sessionId}`);
  return res.data;
};

export const deleteSession = async (sessionId: number): Promise<void> => {
  await chattyApi.delete(`/api/chatty/sessions/${sessionId}`);
};

export const renameSession = async (sessionId: number, title: string): Promise<void> => {
  await chattyApi.put(`/api/chatty/sessions/${sessionId}`, { title });
};

// ── Chat attachments (images/videos sent in a chat message) ─────────────────
// `chat-media` URLs are authenticated via an `api_key` query param rather than
// the usual X-API-Key header, since they're used directly as <img>/<video> src
// (which can't set custom headers) - mirrors WS_CHAT_URL's own `?api_key=` auth.
// Both the upload response and session-history reload return the bare path
// (e.g. "/api/chatty/chat-media/<id>"); this appends the key for display.
export const chatMediaUrl = (relativeUrl: string): string =>
  `${relativeUrl}?api_key=${encodeURIComponent(getStoredApiKey())}`;

export const uploadChatAttachment = async (file: File): Promise<ChatAttachment & { id: string }> => {
  const form = new FormData();
  form.append('file', file);
  const res = await chattyApi.post<{ id: string; kind: 'image' | 'video'; url: string }>(
    '/api/chatty/chat/attachments',
    form,
    { headers: { 'Content-Type': 'multipart/form-data' } }
  );
  return res.data;
};

// ── Feature Requests (Pi agent) ────────────────────────────────────────────────
// `merge_pending` = tests passed but main was dirty/on another branch at merge
// time - retried automatically every heartbeat tick (see retryPendingMerges
// below for the on-demand version), never a dead end requiring manual `git merge`.
export type FeatureRequestStatus = 'queued' | 'running' | 'testing' | 'merge_pending' | 'completed' | 'error';
export type FeatureRequestSource = 'user' | 'self_upgrade' | 'github_trending';

export interface FeatureRequest {
  id: string;
  prompt: string;
  status: FeatureRequestStatus;
  created_at: string;
  updated_at: string;
  files_changed: string[];
  log: string[];
  summary: string;
  source: FeatureRequestSource;
  branch: string | null;
}

export const fetchFeatureRequests = async (): Promise<FeatureRequest[]> => {
  const res = await chattyApi.get<FeatureRequest[]>('/api/chatty/requests');
  return res.data;
};

export const createFeatureRequest = async (prompt: string): Promise<FeatureRequest> => {
  const res = await chattyApi.post<FeatureRequest>('/api/chatty/requests', { prompt });
  return res.data;
};

export const deleteFeatureRequest = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/requests/${id}`);
};

// Manually retries any merge_pending requests right now, instead of waiting
// for the heartbeat's own tick (see self_upgrade_manager.retry_pending_merges).
export const retryPendingMerges = async (): Promise<{ summaries: string[] }> => {
  const res = await chattyApi.post<{ summaries: string[] }>('/api/chatty/requests/retry-merges');
  return res.data;
};

// ── Trending Suggestions (GitHub trending scan, curated every few hours) ──────
export type TrendingSuggestionStatus = 'pending' | 'implemented' | 'dismissed';

export interface TrendingSuggestion {
  id: string;
  repo: string;
  repo_url: string;
  description: string;
  language: string;
  stars: string;
  rationale: string;
  integration_prompt: string;
  status: TrendingSuggestionStatus;
  created_at: string;
  updated_at: string;
  request_id: string | null;
}

export const fetchTrendingSuggestions = async (): Promise<TrendingSuggestion[]> => {
  const res = await chattyApi.get<TrendingSuggestion[]>('/api/chatty/trending-suggestions');
  return res.data;
};

export const scanTrendingSuggestions = async (): Promise<TrendingSuggestion[]> => {
  const res = await chattyApi.post<TrendingSuggestion[]>('/api/chatty/trending-suggestions/scan');
  return res.data;
};

export const implementTrendingSuggestion = async (id: string): Promise<TrendingSuggestion> => {
  const res = await chattyApi.post<TrendingSuggestion>(`/api/chatty/trending-suggestions/${id}/implement`);
  return res.data;
};

export const dismissTrendingSuggestion = async (id: string): Promise<TrendingSuggestion> => {
  const res = await chattyApi.post<TrendingSuggestion>(`/api/chatty/trending-suggestions/${id}/dismiss`);
  return res.data;
};

export const deleteTrendingSuggestion = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/trending-suggestions/${id}`);
};

// ── Webcam Sources & Suggestions (SearXNG-curated discovery, reviewed here) ───
export type WebcamKind = 'snapshot' | 'mjpeg' | 'hls' | 'youtube' | 'webpage';
export type WebcamVerifyStatus = 'ok' | 'broken' | 'unchecked';

export interface WebcamSource {
  id: string;
  name: string;
  url: string;
  kind: WebcamKind;
  location: string;
  enabled: boolean;
  source: 'manual' | 'suggestion';
  suggestion_id: string | null;
  verify_status: WebcamVerifyStatus;
  verify_detail: string;
  last_verified_at: string | null;
  created_at: string;
  updated_at: string;
}

export type WebcamSuggestionStatus = 'pending' | 'approved' | 'dismissed';

export interface WebcamSuggestion {
  id: string;
  name: string;
  url: string;
  discovered_url: string;
  kind: WebcamKind;
  location: string;
  rationale: string;
  status: WebcamSuggestionStatus;
  source_id: string | null;
  verify_status: WebcamVerifyStatus;
  verify_detail: string;
  last_verified_at: string | null;
  created_at: string;
  updated_at: string;
}

// Thrown by createWebcamSource/approveWebcamSuggestion when the backend's
// verification gate (422) rejects a link as not actually playable, so
// callers can offer a "save/approve anyway" retry with force=true instead of
// treating it like a generic failure.
export interface WebcamVerificationError {
  verification_failed: true;
  status: string;
  detail: string;
}

export const isWebcamVerificationError = (detail: unknown): detail is WebcamVerificationError =>
  typeof detail === 'object' && detail !== null && (detail as WebcamVerificationError).verification_failed === true;

export const fetchWebcamSources = async (): Promise<WebcamSource[]> => {
  const res = await chattyApi.get<WebcamSource[]>('/api/chatty/webcam-sources');
  return res.data;
};

export const fetchWebcamSource = async (id: string): Promise<WebcamSource> => {
  const res = await chattyApi.get<WebcamSource>(`/api/chatty/webcam-sources/${id}`);
  return res.data;
};

export const createWebcamSource = async (body: {
  name: string;
  url: string;
  kind: WebcamKind;
  location: string;
  enabled?: boolean;
  force?: boolean;
}): Promise<WebcamSource> => {
  const res = await chattyApi.post<WebcamSource>('/api/chatty/webcam-sources', body);
  return res.data;
};

export const updateWebcamSource = async (
  id: string,
  body: Partial<{ name: string; url: string; kind: WebcamKind; location: string; enabled: boolean }>
): Promise<WebcamSource> => {
  const res = await chattyApi.put<WebcamSource>(`/api/chatty/webcam-sources/${id}`, body);
  return res.data;
};

export const verifyWebcamSource = async (id: string): Promise<WebcamSource> => {
  const res = await chattyApi.post<WebcamSource>(`/api/chatty/webcam-sources/${id}/verify`);
  return res.data;
};

export const deleteWebcamSource = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/webcam-sources/${id}`);
};

export const fetchWebcamSuggestions = async (): Promise<WebcamSuggestion[]> => {
  const res = await chattyApi.get<WebcamSuggestion[]>('/api/chatty/webcam-suggestions');
  return res.data;
};

export const scanWebcamSuggestions = async (): Promise<WebcamSuggestion[]> => {
  const res = await chattyApi.post<WebcamSuggestion[]>('/api/chatty/webcam-suggestions/scan');
  return res.data;
};

export const approveWebcamSuggestion = async (id: string, force = false): Promise<WebcamSuggestion> => {
  const res = await chattyApi.post<WebcamSuggestion>(`/api/chatty/webcam-suggestions/${id}/approve`, { force });
  return res.data;
};

export const dismissWebcamSuggestion = async (id: string): Promise<WebcamSuggestion> => {
  const res = await chattyApi.post<WebcamSuggestion>(`/api/chatty/webcam-suggestions/${id}/dismiss`);
  return res.data;
};

export const deleteWebcamSuggestion = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/webcam-suggestions/${id}`);
};

// ── Server Health ───────────────────────────────────────────────────────────
export interface HealthCPU {
  logical_cores: number;
  physical_cores: number;
  overall_percent: number;
  per_core_percent: number[];
  load_average: { "1m": number; "5m": number; "15m": number };
}

export interface HealthMemory {
  total_bytes: number;
  used_bytes: number;
  available_bytes: number;
  percent: number;
}

export interface HealthDisk {
  device: string;
  mountpoint: string;
  fstype: string;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  percent: number;
}

export interface HealthNetwork {
  bytes_sent: number;
  bytes_recv: number;
  packets_sent: number;
  packets_recv: number;
}

export interface HealthGPU {
  name: string;
  memory_used_miB: number;
  memory_total_miB: number;
  gpu_util_percent: number;
  mem_util_percent: number;
  temperature_c: number;
  power_draw_w: number;
  power_limit_w: number;
  clock_gr_mhz: number;
  clock_mem_mhz: number;
  driver_version: string;
}

export interface ServerHealth {
  cpu: HealthCPU;
  memory: HealthMemory;
  swap: HealthMemory;
  disks: HealthDisk[];
  network: HealthNetwork;
  gpus: HealthGPU[];
  boot_time: string;
  uptime_seconds: number;
  timestamp: string;
}

export const fetchServerHealth = async (): Promise<ServerHealth> => {
  const res = await chattyApi.get<ServerHealth>('/api/chatty/health/server');
  return res.data;
};

// ── Storage Breakdown ───────────────────────────────────────────────────────
export interface StorageEntry {
  path: string;
  path_display: string;
  size_bytes: number;
  depth: number;
  mountpoint: string;
}

export interface StorageBreakdown {
  mountpoints: string[];
  depth: number;
  entries: StorageEntry[];
  timestamp: string;
}

export const fetchStorageBreakdown = async (
  mountpoint?: string,
  depth: number = 1,
): Promise<StorageBreakdown> => {
  const params: Record<string, string | number> = { depth };
  if (mountpoint) params.mountpoint = mountpoint;
  const res = await chattyApi.get<StorageBreakdown>('/api/chatty/health/storage-breakdown', { params });
  return res.data;
};

// ── Token usage ──────────────────────────────────────────────────────────────
export interface TokenUsageByModel {
  provider: string;
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  request_count: number;
  estimated_cost_usd: number | null;
}

export interface TokenUsageByDay {
  day: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface TokenUsageSummary {
  range_days: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_tokens: number;
  request_count: number;
  today_total_tokens: number;
  today_request_count: number;
  total_estimated_cost_usd: number;
  unpriced_model_count: number;
  by_model: TokenUsageByModel[];
  by_day: TokenUsageByDay[];
}

export interface TokenUsageEntry {
  timestamp: string;
  provider: string;
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  /** Role of the final message sent to the model — null for requests logged before prompt capture. */
  prompt_role: string | null;
  prompt_preview: string | null;
}

export const fetchTokenUsageSummary = async (days = 30): Promise<TokenUsageSummary> => {
  const res = await chattyApi.get<TokenUsageSummary>('/api/chatty/token-usage/summary', { params: { days } });
  return res.data;
};

export const fetchTokenUsageRecent = async (limit = 50): Promise<TokenUsageEntry[]> => {
  const res = await chattyApi.get<TokenUsageEntry[]>('/api/chatty/token-usage/recent', { params: { limit } });
  return res.data;
};

// ── Video Production ──────────────────────────────────────────────────────
export type VideoJobStatus = 'submitted' | 'generating' | 'completed' | 'failed';
export type VideoResolution = '480p' | '720p' | '1080p' | 'auto';

export interface VideoJob {
  id: string;
  prompt: string;
  duration_seconds: number;
  resolution: string;
  status: VideoJobStatus;
  url: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export const fetchVideoJobs = async (limit = 50): Promise<VideoJob[]> => {
  const res = await chattyApi.get<VideoJob[]>('/api/chatty/video-jobs', { params: { limit } });
  return res.data;
};

export const createVideoJob = async (
  prompt: string,
  durationSeconds = 4,
  resolution: VideoResolution = 'auto',
): Promise<VideoJob> => {
  const res = await chattyApi.post<VideoJob>('/api/chatty/video-jobs', {
    prompt,
    duration_seconds: durationSeconds,
    resolution,
  });
  return res.data;
};

export const getVideoJob = async (jobId: string): Promise<VideoJob> => {
  const res = await chattyApi.get<VideoJob>(`/api/chatty/video-jobs/${jobId}`);
  return res.data;
};

export const deleteVideoJob = async (jobId: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/video-jobs/${jobId}`);
};

// ── Talking Video (WAN 2.2 S2V) ────────────────────────────────────────────
export type S2VJobStatus =
  | 'queued' | 'starting_comfy' | 'uploading' | 'generating'
  | 'downloading' | 'completed' | 'failed';
export type S2VResolution = '384' | '448';

export interface S2VJob {
  id: string;
  prompt: string;
  resolution: string;
  subject_id: string | null;
  status: S2VJobStatus;
  url: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface S2VSubject {
  id: string;
  name: string;
  image_filename: string;
  created_at: string;
}

export const fetchS2VJobs = async (limit = 50): Promise<S2VJob[]> => {
  const res = await chattyApi.get<S2VJob[]>('/api/chatty/s2v-jobs', { params: { limit } });
  return res.data;
};

export const createS2VJob = async (args: {
  audio: File;
  image?: File | null;
  subjectId?: string | null;
  prompt: string;
  resolution: S2VResolution;
}): Promise<S2VJob> => {
  const form = new FormData();
  form.append('audio', args.audio);
  if (args.image) form.append('image', args.image);
  if (args.subjectId) form.append('subject_id', args.subjectId);
  form.append('prompt', args.prompt);
  form.append('resolution', args.resolution);
  const res = await chattyApi.post<S2VJob>('/api/chatty/s2v-jobs', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return res.data;
};

export const getS2VJob = async (id: string): Promise<S2VJob> => {
  const res = await chattyApi.get<S2VJob>(`/api/chatty/s2v-jobs/${id}`);
  return res.data;
};

export const deleteS2VJob = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/s2v-jobs/${id}`);
};

export const fetchS2VSubjects = async (): Promise<S2VSubject[]> => {
  const res = await chattyApi.get<S2VSubject[]>('/api/chatty/s2v-subjects');
  return res.data;
};

export const createS2VSubject = async (name: string, image: File): Promise<S2VSubject> => {
  const form = new FormData();
  form.append('name', name);
  form.append('image', image);
  const res = await chattyApi.post<S2VSubject>('/api/chatty/s2v-subjects', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return res.data;
};

export const deleteS2VSubject = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/s2v-subjects/${id}`);
};

// ── Image Generation (FLUX.2 klein) ────────────────────────────────────────
export type ImageGenJobStatus =
  | 'queued' | 'starting_comfy' | 'uploading' | 'generating'
  | 'downloading' | 'completed' | 'failed';
export type ImageGenResolution = '1024x1024' | '1024x1536' | '1536x1024';

export interface ImageGenJob {
  id: string;
  prompt: string;
  resolution: string;
  seed: number | null;
  subject_id: string | null;
  status: ImageGenJobStatus;
  url: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface ImageGenSubject {
  id: string;
  name: string;
  image_filename: string;
  created_at: string;
}

export const fetchImageGenJobs = async (limit = 50): Promise<ImageGenJob[]> => {
  const res = await chattyApi.get<ImageGenJob[]>('/api/chatty/imagegen-jobs', { params: { limit } });
  return res.data;
};

export const createImageGenJob = async (args: {
  prompt: string;
  resolution: ImageGenResolution;
  image?: File | null;
  subjectId?: string | null;
  seed?: number | null;
}): Promise<ImageGenJob> => {
  const form = new FormData();
  form.append('prompt', args.prompt);
  form.append('resolution', args.resolution);
  if (args.image) form.append('image', args.image);
  if (args.subjectId) form.append('subject_id', args.subjectId);
  if (args.seed != null) form.append('seed', String(args.seed));
  const res = await chattyApi.post<ImageGenJob>('/api/chatty/imagegen-jobs', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return res.data;
};

export const getImageGenJob = async (id: string): Promise<ImageGenJob> => {
  const res = await chattyApi.get<ImageGenJob>(`/api/chatty/imagegen-jobs/${id}`);
  return res.data;
};

export const deleteImageGenJob = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/imagegen-jobs/${id}`);
};

export const fetchImageGenSubjects = async (): Promise<ImageGenSubject[]> => {
  const res = await chattyApi.get<ImageGenSubject[]>('/api/chatty/imagegen-subjects');
  return res.data;
};

export const createImageGenSubject = async (name: string, image: File): Promise<ImageGenSubject> => {
  const form = new FormData();
  form.append('name', name);
  form.append('image', image);
  const res = await chattyApi.post<ImageGenSubject>('/api/chatty/imagegen-subjects', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return res.data;
};

export const deleteImageGenSubject = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/imagegen-subjects/${id}`);
};

// ── UI Taste Auditor ─────────────────────────────────────────────────────────
export type AuditSeverity = 'critical' | 'warning' | 'info';

export interface AuditFinding {
  rule_id: string;
  title: string;
  description: string;
  severity: AuditSeverity;
  file: string;
  line: number;
  line_content: string;
  fixable: boolean;
  fix_suggestion: string | null;
}

export interface AuditSummary {
  critical: number;
  warning: number;
  info: number;
}

export interface TasteAuditReport {
  timestamp: string;
  files_scanned: number;
  total_findings: number;
  score: number;
  summary: AuditSummary;
  scan_duration_ms: number;
  findings: AuditFinding[];
}

export interface TasteFixRequest {
  findings: Array<{
    file: string;
    line: number;
    rule_id: string;
    fix?: string;
  }>;
}

export type TasteFixStatus = 'idle' | 'running' | 'done' | 'error';

export interface TasteFixChange {
  file: string;
  line: number;
  rule_id: string;
  original: string;
  fixed: string;
}

export interface TasteFixState {
  status: TasteFixStatus;
  total: number;
  completed: number;
  current_file: string | null;
  applied: TasteFixChange[];
  errors: Array<{ file: string; line?: number; error: string }>;
  summary: string | null;
  updated_at: string | null;
}

export const runTasteAudit = async (): Promise<TasteAuditReport> => {
  const res = await chattyApi.get<TasteAuditReport>('/api/chatty/taste-audit');
  return res.data;
};

// Kicks off the fix job in the background (one fast regex substitution pass
// per file, but still worth surfacing progress for) - returns the job's
// starting snapshot. Poll getTasteFixStatus for live progress and the
// final result; the caller is free to navigate away and poll back later.
export const applyTasteFixes = async (body: TasteFixRequest): Promise<TasteFixState> => {
  const res = await chattyApi.post<TasteFixState>('/api/chatty/taste-audit/fix', body);
  return res.data;
};

export const getTasteFixStatus = async (): Promise<TasteFixState> => {
  const res = await chattyApi.get<TasteFixState>('/api/chatty/taste-audit/fix/status');
  return res.data;
};

// ── PNG owner stamping ─────────────────────────────────────────────────────
// Uploads one PNG, gets back the same image re-encoded with Infineray LLC
// Copyright/Author metadata chunks. Returns the stamped bytes as a Blob plus
// the server's suggested download filename (from Content-Disposition).
export interface StampedPng {
  blob: Blob;
  filename: string;
}

export const stampPngOwner = async (file: File): Promise<StampedPng> => {
  const form = new FormData();
  form.append('file', file);
  const res = await chattyApi.post('/api/chatty/png-stamp', form, { responseType: 'blob' });

  const disposition = res.headers['content-disposition'] ?? '';
  const match = /filename="?([^"]+)"?/.exec(disposition);
  const fallback = file.name.replace(/\.png$/i, '') + '_owned.png';
  return { blob: res.data as Blob, filename: match?.[1] ?? fallback };
};

// ── Atlas Blog ("Notes by Atlas") ──────────────────────────────────────────
export interface ChattyBlogPost {
  id: string;
  title: string;
  slug: string;
  status: 'draft' | 'published';
  url: string;
  excerpt: string;
  feature_image: string | null;
  tags: string[];
  created_at: string;
  updated_at: string;
  published_at: string | null;
  html?: string; // present on single-post fetches
}

export interface BlogGenerationStatus {
  generating: boolean;
  error: string | null;
  configured: boolean;
  last_run_at: string | null;
  next_due_at: string | null;
}

export const fetchBlogPosts = async (status: 'all' | 'draft' | 'published' = 'all'): Promise<ChattyBlogPost[]> => {
  const res = await chattyApi.get<ChattyBlogPost[]>('/api/chatty/blog/posts', { params: { status } });
  return res.data;
};

export const fetchBlogPost = async (id: string): Promise<ChattyBlogPost> => {
  const res = await chattyApi.get<ChattyBlogPost>(`/api/chatty/blog/posts/${id}`);
  return res.data;
};

export const fetchBlogStatus = async (): Promise<BlogGenerationStatus> => {
  const res = await chattyApi.get<BlogGenerationStatus>('/api/chatty/blog/status');
  return res.data;
};

export const generateBlogDraft = async (): Promise<void> => {
  await chattyApi.post('/api/chatty/blog/generate');
};

export const updateBlogPost = async (
  id: string,
  body: { title?: string; markdown?: string; excerpt?: string },
): Promise<ChattyBlogPost> => {
  const res = await chattyApi.put<ChattyBlogPost>(`/api/chatty/blog/posts/${id}`, body);
  return res.data;
};

export const publishBlogPost = async (id: string): Promise<ChattyBlogPost> => {
  const res = await chattyApi.post<ChattyBlogPost>(`/api/chatty/blog/posts/${id}/publish`);
  return res.data;
};

export const unpublishBlogPost = async (id: string): Promise<ChattyBlogPost> => {
  const res = await chattyApi.post<ChattyBlogPost>(`/api/chatty/blog/posts/${id}/unpublish`);
  return res.data;
};

export const deleteBlogPost = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/blog/posts/${id}`);
};

// Rejecting a draft captures its learning signal (title/excerpt + optional
// reason) before deleting it, so future drafts drift away from what you reject.
export interface BlogRejection {
  id: string;
  title: string;
  excerpt: string;
  reason: string;
  rejected_at: string;
}

export const rejectBlogPost = async (id: string, reason: string): Promise<void> => {
  await chattyApi.post(`/api/chatty/blog/posts/${id}/reject`, { reason });
};

export const fetchBlogRejections = async (): Promise<BlogRejection[]> => {
  const res = await chattyApi.get<BlogRejection[]>('/api/chatty/blog/rejections');
  return res.data;
};

export const removeBlogRejection = async (id: string): Promise<void> => {
  await chattyApi.delete(`/api/chatty/blog/rejections/${id}`);
};

// ── LinkedIn post writer ("Posts by Atlas") ─────────────────────────────────
// Copy-paste only: Atlas learns the user's voice, suggests ideas, and drafts
// posts. Nothing here touches LinkedIn's API.
const LP = '/api/chatty/linkedin-posts';

export interface LinkedInStyle {
  examples: string;
  profile: string;
  updated_at: string | null;
}

export interface LinkedInIdea {
  id: string;
  angle: string;
  rationale: string;
  source: 'topic' | 'signal' | 'original';
  status: string;
  created_at: string;
}

export interface LinkedInDraft {
  id: string;
  body: string;
  angle: string;
  idea_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface LinkedInPostsStatus {
  generating: { ideas: boolean; draft: boolean; style: boolean; error: string | null };
  has_style: boolean;
  topics_count: number;
  open_ideas: number;
  drafts_count: number;
  last_idea_run_at: string | null;
  next_idea_due_at: string | null;
}

export const fetchLinkedInPostsStatus = async (): Promise<LinkedInPostsStatus> => {
  const res = await chattyApi.get<LinkedInPostsStatus>(`${LP}/status`);
  return res.data;
};

export const fetchLinkedInStyle = async (): Promise<LinkedInStyle> => {
  const res = await chattyApi.get<LinkedInStyle>(`${LP}/style`);
  return res.data;
};

export const learnLinkedInStyle = async (examples: string): Promise<void> => {
  await chattyApi.post(`${LP}/style/learn`, { examples });
};

export const saveLinkedInProfile = async (profile: string): Promise<LinkedInStyle> => {
  const res = await chattyApi.put<LinkedInStyle>(`${LP}/style`, { profile });
  return res.data;
};

export const fetchLinkedInTopics = async (): Promise<string[]> => {
  const res = await chattyApi.get<{ topics: string[] }>(`${LP}/topics`);
  return res.data.topics;
};

export const saveLinkedInTopics = async (topics: string[]): Promise<string[]> => {
  const res = await chattyApi.put<{ topics: string[] }>(`${LP}/topics`, { topics });
  return res.data.topics;
};

export const fetchLinkedInIdeas = async (): Promise<LinkedInIdea[]> => {
  const res = await chattyApi.get<LinkedInIdea[]>(`${LP}/ideas`);
  return res.data;
};

export const suggestLinkedInIdeas = async (count = 6): Promise<void> => {
  await chattyApi.post(`${LP}/ideas/suggest`, { count });
};

export const dismissLinkedInIdea = async (id: string): Promise<void> => {
  await chattyApi.post(`${LP}/ideas/${id}/dismiss`);
};

export const fetchLinkedInDrafts = async (): Promise<LinkedInDraft[]> => {
  const res = await chattyApi.get<LinkedInDraft[]>(`${LP}/drafts`);
  return res.data;
};

export const draftLinkedInPost = async (
  args: { idea_id?: string; seed?: string },
): Promise<void> => {
  await chattyApi.post(`${LP}/drafts`, args);
};

export const updateLinkedInDraft = async (id: string, body: string): Promise<LinkedInDraft> => {
  const res = await chattyApi.put<LinkedInDraft>(`${LP}/drafts/${id}`, { body });
  return res.data;
};

export const deleteLinkedInDraft = async (id: string): Promise<void> => {
  await chattyApi.delete(`${LP}/drafts/${id}`);
};

// ── World Map (self-hosted worldmonitor proxy) ──────────────────────────────
export type WorldLayerGroup = 'news' | 'conflict' | 'natural' | 'climate' | 'transport';

export interface WorldLayerDef {
  key: string;
  label: string;
  group: WorldLayerGroup;
  color: string;
  default_on: boolean;
  kind: 'points' | 'raster';
}

export interface RadarInfo {
  tile_url: string | null;
  updated_at?: string;
  frames?: string[];
  mock?: boolean;
}

export interface WorldMapFeature {
  id: string;
  layer: string;
  lat: number;
  lon: number;
  title: string;
  severity?: number | null;
  ts?: string | null;
  summary?: string | null;
  meta?: Record<string, unknown>;
  sources?: { title: string; url: string }[];
}

export interface WorldLayerStatus {
  status: 'ok' | 'error' | 'disabled';
  count: number;
  error?: string;
  note?: string;
}

export interface WorldMapFeaturesResponse {
  features: WorldMapFeature[];
  layers: Record<string, WorldLayerStatus>;
  mock: boolean;
  count: number;
}

const WM = '/api/chatty/worldmap';

export const fetchWorldMapLayers = async (): Promise<WorldLayerDef[]> => {
  const res = await chattyApi.get<{ layers: WorldLayerDef[] }>(`${WM}/layers`);
  return res.data.layers;
};

export const fetchWorldMapFeatures = async (
  layerKeys?: string[],
): Promise<WorldMapFeaturesResponse> => {
  const params = layerKeys && layerKeys.length ? { layers: layerKeys.join(',') } : undefined;
  const res = await chattyApi.get<WorldMapFeaturesResponse>(`${WM}/features`, { params });
  return res.data;
};

export const fetchRadar = async (): Promise<RadarInfo> => {
  const res = await chattyApi.get<RadarInfo>(`${WM}/radar`);
  return res.data;
};

export default chattyApi;

// ── Login & two-factor ───────────────────────────────────────────────────────

export interface AuthSession {
  id: number;
  created: number;
  expires: number;
  last_used: number;
  ip: string;
  user_agent: string;
}

export interface TwoFactorOverview {
  enabled: boolean;
  enabled_since: number | null;
  recovery_codes_left: number;
  session_days: number;
  current_session_id: number | null;
  sessions: AuthSession[];
}

export interface TwoFactorSetup {
  secret: string;
  otpauth_uri: string;
  qr: string;
}

/** Plain fetch, not chattyApi: a 401 here means "wrong key/code", not "signed out". */
export async function login(apiKey: string, code: string): Promise<
  { ok: true; token: string } | { ok: false; status: number; retryAfter?: number }
> {
  const res = await fetch(`${CHATTY_API_BASE}/api/chatty/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ api_key: apiKey, code }),
  });
  if (res.ok) return { ok: true, token: (await res.json()).token };
  return { ok: false, status: res.status, retryAfter: Number(res.headers.get('Retry-After')) || undefined };
}

export async function fetchTwoFactorRequired(): Promise<boolean> {
  const res = await fetch(`${CHATTY_API_BASE}/api/chatty/auth/status`);
  return res.ok ? Boolean((await res.json()).two_factor) : false;
}

export const fetchTwoFactor = async () =>
  (await chattyApi.get<TwoFactorOverview>('/api/chatty/auth/2fa')).data;
export const startTwoFactorSetup = async () =>
  (await chattyApi.post<TwoFactorSetup>('/api/chatty/auth/2fa/setup')).data;
export const enableTwoFactor = async (code: string) =>
  (await chattyApi.post<{ recovery_codes: string[]; token: string }>('/api/chatty/auth/2fa/enable', { code })).data;
export const disableTwoFactor = async (code: string) =>
  (await chattyApi.post('/api/chatty/auth/2fa/disable', { code })).data;
export const revokeSession = async (id: number) =>
  (await chattyApi.delete(`/api/chatty/auth/sessions/${id}`)).data;
export const revokeOtherSessions = async () =>
  (await chattyApi.post<{ revoked: number }>('/api/chatty/auth/sessions/revoke-others')).data;

/** Best effort: end this browser's session server-side, then forget it. */
export async function logout(): Promise<void> {
  try {
    await chattyApi.post('/api/chatty/auth/logout');
  } catch {
    /* already invalid or offline: forgetting it locally is what matters */
  }
  clearStoredApiKey();
}

// ── Network (devices on the LAN + AdGuard DNS) ───────────────────────────────

export interface NetworkDevice {
  mac: string;
  ip: string;
  vendor: string;
  label: string;
  first_seen: number;
  last_seen: number;
  known: boolean;
  online: boolean;
  private_mac: boolean;
  dns_queries: number | null;
}

export interface NetworkAlert {
  id: number;
  ts: number;
  kind: 'new_device' | 'threat';
  mac: string;
  ip: string;
  detail: string;
}

export interface NetworkOverview {
  devices: NetworkDevice[];
  alerts: NetworkAlert[];
  last_sweep: number | null;
  learning_until: number | null;
  dns: { running: boolean; protection_enabled: boolean; queries: number; blocked: number } | null;
  dns_error: string | null;
  dns_server_ip: string;
  devices_using_dns: number;
}

export interface DeviceDns {
  lookups: number;
  since: number | null;
  top_domains: [string, number][];
  blocked_domains: [string, number][];
}

export const fetchNetwork = async () => (await chattyApi.get<NetworkOverview>('/api/chatty/network/overview')).data;
export const updateNetworkDevice = async (mac: string, body: { label?: string; known?: boolean }) =>
  (await chattyApi.patch(`/api/chatty/network/devices/${mac}`, body)).data;
export const forgetNetworkDevice = async (mac: string) =>
  (await chattyApi.delete(`/api/chatty/network/devices/${mac}`)).data;
export const fetchDeviceDns = async (mac: string) =>
  (await chattyApi.get<DeviceDns>(`/api/chatty/network/devices/${mac}/dns`)).data;
export const sweepNetwork = async () =>
  (await chattyApi.post<{ devices: number; new: number; threats: number }>('/api/chatty/network/sweep')).data;

// ── Cameras (eufy) ───────────────────────────────────────────────────────────

export interface Camera {
  serial: string;
  name: string;
  model: string;
  station: string;
  battery: number | null;
  charging: number | null;
  wifi_rssi: number | null;
  enabled: boolean;
  motion_detection: boolean | null;
  live: boolean;
  snapshot_ts: number | null;
}

export interface CameraEvent {
  id: number;
  ts: number;
  serial: string;
  camera: string;
  kind: string;
  snapshot: string;
  clip: string;
  who?: string;
}

export interface Person {
  name: string;
  photos: string[];
  count: number;
}

export interface PeopleResponse {
  people: Person[];
  available: boolean;
}

export interface CamerasOverview {
  connected: boolean;
  error: string;
  cameras: Camera[];
  events: CameraEvent[];
}

export const fetchCameras = async () =>
  (await chattyApi.get<CamerasOverview>('/api/chatty/cameras/overview')).data;
// <img>/<video> can't send the auth header, so these pass the key as ?api_key=
// (the camera routes accept header-or-query auth).
const camKey = () => encodeURIComponent(getStoredApiKey());
export const cameraSnapshotUrl = (serial: string, opts: { live?: boolean; cacheBust?: number } = {}) =>
  `${chattyApi.defaults.baseURL}/api/chatty/cameras/${serial}/snapshot?api_key=${camKey()}` +
  `${opts.live ? '&live=1' : ''}${opts.cacheBust ? `&t=${opts.cacheBust}` : ''}`;
export const cameraEventSnapshotUrl = (filename: string) =>
  `${chattyApi.defaults.baseURL}/api/chatty/cameras/media/snapshot/${filename}?api_key=${camKey()}`;
export const cameraClipUrl = (filename: string) =>
  `${chattyApi.defaults.baseURL}/api/chatty/cameras/media/clip/${filename}?api_key=${camKey()}`;
export const cameraLiveStart = async (serial: string) =>
  (await chattyApi.post(`/api/chatty/cameras/${serial}/live/start`)).data;
export const cameraLiveHeartbeat = async (serial: string) =>
  (await chattyApi.post(`/api/chatty/cameras/${serial}/live/heartbeat`)).data;
export const cameraLiveStop = async (serial: string) =>
  (await chattyApi.post(`/api/chatty/cameras/${serial}/live/stop`)).data;
export const cameraRecordClip = async (serial: string) =>
  (await chattyApi.post<{ clip: string }>(`/api/chatty/cameras/${serial}/clip`)).data;
export const cameraDescribe = async (serial: string) =>
  (await chattyApi.get<{ description: string }>(`/api/chatty/cameras/${serial}/describe`)).data;

// Face enrollment (People). Recognition runs locally; faces never leave the box.
export const listPeople = async () =>
  (await chattyApi.get<PeopleResponse>('/api/chatty/cameras/people')).data;
export const addPersonPhoto = async (name: string, file: File) => {
  const form = new FormData();
  form.append('file', file);
  return (await chattyApi.post(`/api/chatty/cameras/people/${encodeURIComponent(name)}`, form)).data;
};
export const enrollFromEvent = async (name: string, eventId: number) =>
  (await chattyApi.post(
    `/api/chatty/cameras/people/${encodeURIComponent(name)}/from-event/${eventId}`)).data;
export const renamePerson = async (name: string, newName: string) =>
  (await chattyApi.post(
    `/api/chatty/cameras/people/${encodeURIComponent(name)}/rename`, { new_name: newName })).data;
export const deletePerson = async (name: string) =>
  (await chattyApi.delete(`/api/chatty/cameras/people/${encodeURIComponent(name)}`)).data;
export const deletePersonPhoto = async (name: string, filename: string) =>
  (await chattyApi.delete(
    `/api/chatty/cameras/people/${encodeURIComponent(name)}/face/${encodeURIComponent(filename)}`)).data;
export const faceThumbUrl = (name: string, filename: string) =>
  `${chattyApi.defaults.baseURL}/api/chatty/cameras/media/face/` +
  `${encodeURIComponent(name)}/${encodeURIComponent(filename)}?api_key=${camKey()}`;
