import axios from 'axios';
import { getStoredApiKey, handleUnauthorized } from './chattyApi';

export const api = axios.create({
  baseURL: '/api/explorer',
});

api.interceptors.request.use((config) => {
  const key = getStoredApiKey();
  if (key) {
    config.headers['X-API-Key'] = key;
  }
  return config;
});

api.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error?.response?.status === 401) handleUnauthorized();
    return Promise.reject(error);
  },
);

export interface Order {
  id: string;
  original_id: string;
  date: string;
  total: number;
  source: string;
  items_summary: string;
}

export interface Item {
  name: string;
  price: number;
  quantity: number;
  total_price: number;
  category: string;
  date: string;
  source: string;
  order_id?: string;
  /** The name it was imported with, when you've renamed the item. */
  original_name?: string | null;
  /** Your note on this purchase. */
  note?: string | null;
  /** For an item typed in for a bank charge: its id. */
  item_id?: number | null;
}

export const fetchOrders = async () => {
  const response = await api.get<Order[]>('/orders');
  return response.data;
};

export const fetchItems = async () => {
  const response = await api.get<Item[]>('/items');
  return response.data;
};

export const fetchItemHistory = async (itemName: string) => {
  const response = await api.get<Item[]>(`/items/${encodeURIComponent(itemName)}/history`);
  return response.data;
};

export const fetchOrderItems = async (orderId: string) => {
  const response = await api.get<Item[]>(`/orders/${orderId}/items`);
  return response.data;
};

export const fetchAllCategories = async () => {
  const response = await api.get<{ categories: string[] }>('/categories/list');
  return response.data.categories;
};

export const updateItemCategory = async (itemName: string, newCategory: string) => {
  const response = await api.patch<{ success: boolean; message: string }>('/items/category', {
    item_name: itemName,
    new_category: newCategory,
  });
  return response.data;
};

// ==================== Exercise Types ====================

export interface Exercise {
  id: number;
  name: string;
  category: string;
  muscle_group: string;
  description: string;
  video_url: string;
  is_bfs_core: boolean;
}

export interface WorkoutSession {
  id: number;
  program_id?: number;
  workout_date: string;
  workout_type: string;
  duration_minutes: number;
  notes: string;
  exercise_count?: number;
  total_volume?: number;
  sets?: WorkoutSet[];
}

export interface WorkoutSet {
  id: number;
  session_id: number;
  exercise_id: number;
  exercise_name?: string;
  category?: string;
  muscle_group?: string;
  set_number: number;
  reps: number;
  weight: number;
  rpe: number;
  notes: string;
}

export interface PersonalRecord {
  id: number;
  exercise_id: number;
  exercise_name: string;
  record_type: string;
  value: number;
  date_achieved: string;
  session_id?: number;
  notes: string;
}

export interface BodyMeasurement {
  id: number;
  measurement_date: string;
  weight?: number;
  body_fat_percentage?: number;
  chest?: number;
  waist?: number;
  hips?: number;
  arms?: number;
  thighs?: number;
  calves?: number;
  notes: string;
}

export interface ExerciseStats {
  total_workouts: number;
  total_sets: number;
  total_volume: number;
  last_workout_date: string;
  workouts_last_30_days: number;
}

export interface ProgressData {
  workout_date: string;
  max_weight: number;
  avg_weight: number;
  total_volume: number;
  max_reps: number;
}

// ==================== Exercise API Functions ====================

export const fetchExercises = async () => {
  const response = await api.get<Exercise[]>('/exercises');
  return response.data;
};

export const fetchExercise = async (exerciseId: number) => {
  const response = await api.get<Exercise>(`/exercises/${exerciseId}`);
  return response.data;
};

export const fetchExerciseHistory = async (exerciseId: number, limit: number = 20) => {
  const response = await api.get<WorkoutSet[]>(`/exercises/${exerciseId}/history?limit=${limit}`);
  return response.data;
};

export const fetchExerciseProgress = async (exerciseId: number, days: number = 90) => {
  const response = await api.get<ProgressData[]>(`/exercises/${exerciseId}/progress?days=${days}`);
  return response.data;
};

export const fetchWorkouts = async (limit: number = 10) => {
  const response = await api.get<WorkoutSession[]>(`/workouts?limit=${limit}`);
  return response.data;
};

export const fetchWorkoutDetails = async (sessionId: number) => {
  const response = await api.get<WorkoutSession>(`/workouts/${sessionId}`);
  return response.data;
};

export const createWorkout = async (workout: Omit<WorkoutSession, 'id' | 'exercise_count' | 'total_volume'>) => {
  const response = await api.post<{ id: number; message: string }>('/workouts', workout);
  return response.data;
};

export const addSetToWorkout = async (workoutSet: Omit<WorkoutSet, 'id' | 'exercise_name' | 'category' | 'muscle_group'>) => {
  const response = await api.post<{ id: number; message: string }>('/workouts/sets', workoutSet);
  return response.data;
};

export const deleteWorkout = async (sessionId: number) => {
  const response = await api.delete<{ message: string }>(`/workouts/${sessionId}`);
  return response.data;
};

export const fetchPersonalRecords = async (exerciseId?: number) => {
  const url = exerciseId ? `/personal-records?exercise_id=${exerciseId}` : '/personal-records';
  const response = await api.get<PersonalRecord[]>(url);
  return response.data;
};

export const addPersonalRecord = async (record: Omit<PersonalRecord, 'id' | 'exercise_name'>) => {
  const response = await api.post<{ id: number; message: string }>('/personal-records', record);
  return response.data;
};

export const fetchExerciseStats = async () => {
  const response = await api.get<ExerciseStats>('/exercise-stats');
  return response.data;
};

export const fetchBodyMeasurements = async (limit: number = 50) => {
  const response = await api.get<BodyMeasurement[]>(`/body-measurements?limit=${limit}`);
  return response.data;
};

export const addBodyMeasurement = async (measurement: Omit<BodyMeasurement, 'id'>) => {
  const response = await api.post<{ id: number; message: string }>('/body-measurements', measurement);
  return response.data;
};

// ---- Order file import ----------------------------------------------------

export type ImportSource = 'amazon' | 'walmart' | 'generic' | 'rocketmoney';

export type GenericField =
  | 'date' | 'item' | 'quantity' | 'unit_price' | 'total' | 'order_id' | 'vendor' | 'category';

export type ColumnMapping = Record<GenericField, string | null>;

export interface ImportSampleOrder {
  order_id: string;
  date: string | null;
  vendor: string;
  total: number;
  exists: boolean;
  item_count: number;
  items: { name: string; quantity: number; total_price: number }[];
}

export interface ImportResult {
  source: ImportSource;
  file_name: string;
  committed: boolean;
  orders_found: number;
  new_orders: number;
  existing_orders: number;
  items_found: number;
  total_amount: number;
  date_range: [string, string] | null;
  sample: ImportSampleOrder[];
  errors: { row?: number; order_id?: string; file?: string; error: string }[];
  error_count: number;
  // generic only
  columns?: string[];
  mapping?: ColumnMapping;
  mapping_error?: string;
  sample_rows?: Record<string, string>[];
  row_count?: number;
  // rocketmoney only (orders_* fields count transactions)
  rocketmoney?: {
    updated: number;
    unchanged: number;
    new_spending: number;
    new_transfers: number;
    new_ignored: number;
    new_covered: number;
  };
}

export const uploadOrderFile = async (
  step: 'preview' | 'commit',
  source: ImportSource,
  file: File,
  opts: { mapping?: ColumnMapping | null; vendor?: string } = {},
) => {
  const form = new FormData();
  form.append('source', source);
  form.append('file', file);
  if (opts.mapping) form.append('mapping', JSON.stringify(opts.mapping));
  if (opts.vendor) form.append('vendor', opts.vendor);
  const response = await api.post<ImportResult>(`/import/${step}`, form);
  return response.data;
};

// ---- Spending breakdown (subtotal / taxes / fees / tips / total) ----------

export interface SpendingBucket {
  subtotal: number;
  tax: number;
  fees: number;
  tip: number;
  unbroken: number;
  total: number;
  orders: number;
  orders_unbroken: number;
}

export interface SpendingBreakdown {
  current_month: string;
  current_year: string;
  month: SpendingBucket;
  year: SpendingBucket;
  all: SpendingBucket;
}

export const fetchSpendingBreakdown = async () => {
  const response = await api.get<SpendingBreakdown>('/spending/breakdown');
  return response.data;
};

// ---- Analytics -------------------------------------------------------------

export interface AnalyticsCategory {
  category: string;
  spend: number;
  prev_spend: number;
  change_pct: number | null;
  share: number;
  units: number;
  top_items: { name: string; spend: number; qty: number }[];
}

export interface AnalyticsItem {
  name: string;
  category: string;
  spend: number;
  qty: number;
  purchases: number;
  last_date: string;
  stores: string[];
}

export interface AnalyticsData {
  range: { start: string; end: string; prev_start: string; prev_end: string };
  store: string | null;
  stores_available: string[];
  kpis: {
    total: number;
    prev_total: number;
    total_change_pct: number | null;
    orders: number;
    prev_orders: number;
    avg_order: number;
    per_month: number;
    months: number;
    months_in_range: number;
    item_spend: number;
    overhead: number;
    tips: number;
    units: number;
  };
  monthly: { month: string; total: number; orders: number; by_category: Record<string, number>; overhead: number; in_range: boolean }[];
  categories: AnalyticsCategory[];
  stores: { store: string; spend: number; orders: number; share: number; prev_spend: number; change_pct: number | null }[];
  top_items: AnalyticsItem[];
  frequent: AnalyticsItem[];
  biggest: { name: string; spend: number; qty: number; date: string; store: string; category: string; order_id: string }[];
  price_watch: { name: string; first_price: number; first_date: string; last_price: number; last_date: string; change_pct: number; purchases: number }[];
  gaps: { from: string; to: string; months: number }[];
  uncategorized: { spend: number; share: number };
}

export const fetchAnalytics = async (params: { start?: string; end?: string; store?: string }) => {
  const response = await api.get<AnalyticsData>('/analytics', { params });
  return response.data;
};

export interface CategorizeStatus {
  uncategorized_items: number;
  uncategorized_spend: number;
  job: {
    running: boolean;
    run_id?: string;
    total?: number;
    done?: number;
    categorized?: number;
    left_as_other?: number;
    errors?: number;
    error?: string | null;
    finished_at?: string | null;
  };
  last_run: { run_id: string; items: number; by_category: Record<string, number>; finished_at: string | null } | null;
}

export const fetchCategorizeStatus = async () => (await api.get<CategorizeStatus>('/categorize/status')).data;
export const startCategorize = async () => (await api.post<CategorizeStatus>('/categorize/start', {})).data;
export const undoCategorize = async () =>
  (await api.post<{ reverted: number; run_id?: string }>('/categorize/undo')).data;

// ── Security (access log) ───────────────────────────────────────────────────

export type AuthOutcome = 'ok' | 'bad_key' | 'no_key' | 'locked' | null;
export type AddressKind = 'trusted' | 'local' | 'unrecognized';

export interface SecurityAddress {
  ip: string;
  kind: AddressKind;
  label: string;
  first_seen: string;
  last_seen: string;
  requests: number;
  ok: number;
  bad_key: number;
  no_key: number;
  locked: number;
  not_found: number;
  user_agent: string | null;
}

export interface SecurityOverview {
  days: number;
  since: string;
  logging_since: string | null;
  viewer_ip: string;
  viewer_kind: AddressKind | null;
  totals: { requests: number; addresses: number; ok: number; bad_key: number; no_key: number; locked: number };
  alerts: { unrecognized_logins: number; guessing_addresses: number };
  ips: SecurityAddress[];
  daily: { day: string; requests: number; ok: number; failed: number; no_key: number }[];
  trusted: { ip: string; label: string }[];
}

export interface AccessLogRow {
  id: number;
  ts: string;
  app: string;
  ip: string;
  method: string;
  path: string;
  status: number;
  auth: AuthOutcome;
  user_agent: string;
  ms: number;
  kind: AddressKind;
}

export const fetchSecurityOverview = async (days: number) => {
  const response = await api.get<SecurityOverview>('/security/overview', { params: { days } });
  return response.data;
};

export const fetchAccessLog = async (params: {
  limit?: number;
  ip?: string;
  only?: 'failed' | 'ok' | 'unrecognized';
  before_id?: number;
}) => {
  const response = await api.get<AccessLogRow[]>('/security/requests', { params });
  return response.data;
};

export const trustAddress = async (ip: string, label: string) => {
  await api.post('/security/trust', { ip, label });
};

export const untrustAddress = async (ip: string) => {
  await api.delete(`/security/trust/${encodeURIComponent(ip)}`);
};

// ---- Records › Breakdown ----------------------------------------------------

export interface BreakdownLine {
  date: string;
  name: string;
  store: string;
  qty: number;
  unit: number | null;
  total: number;
  order_id: string;
  rm_id?: number | null;
  /** The year whose Yearly period this charge belongs to, when it's marked yearly. */
  yearly?: string | null;
  note?: string | null;
  /** For an item typed in for a bank charge: that charge's name. */
  txn_name?: string | null;
  /** For an item from an imported order: its imported name (renames don't change it). */
  orig?: string | null;
  /** For an item typed in for a bank charge: its id. */
  item_id?: number | null;
}

export interface YearlyRule {
  id: number;
  kind: 'charge' | 'merchant';
  txn_id: number | null;
  name: string;
  amount: number | null;
  date: string | null;
  charges: number;
}

export const fetchYearlyRules = async () => (await api.get<{ rules: YearlyRule[] }>('/yearly')).data.rules;
export const setYearly = async (txnId: number, yearly: boolean, scope: 'charge' | 'merchant') =>
  (await api.put<{ merchant: string }>('/yearly', { txn_id: txnId, yearly, scope })).data;
export const deleteYearlyRule = async (ruleId: number) => (await api.delete(`/yearly/${ruleId}`)).data;

export interface BreakdownCategory {
  category: string;
  spend: number;
  share: number;
  units: number;
  orders: number;
  prev_spend: number;
  change: number;
  change_pct: number | null;
  typical: number | null;
  lines: BreakdownLine[];
  /** The budget this category counts toward, for the period (monthly budget × months). */
  budget?: {
    name: string;
    amount: number;
    monthly: number;
    /** Spent against that budget: every category counting toward it, tax & fees included. */
    spent: number;
    sources: string[];
    own: boolean;
  };
}

export interface BreakdownData {
  /** Income transactions in the period, newest first. */
  income?: { id: number; date: string; name: string; amount: number; account: string; note: string | null; manual?: boolean }[];
  /** If every budget gets fully used (ones already over count at what was spent). */
  projection?: {
    budget_left: number;
    over_budget: number;
    over_count: number;
    spend_if_used: number;
    spent: number;
    saved_if_used: number | null;
  } | null;
  /** All budgets for the period; null for the Yearly period. */
  budget_total?: number | null;
  range: { start: string; end: string; prev_start: string; prev_end: string };
  yearly: string | null;
  store: string | null;
  stores_available: string[];
  summary: {
    total: number;
    prev_total: number;
    change_pct: number | null;
    item_spend: number;
    overhead: number;
    prev_overhead: number;
    orders: number;
    prev_orders: number;
    categories: number;
    typical_months: number;
    yearly_spend: number;
    moved_to_yearly: { total: number; count: number; years: string[] };
    /** Income in the period (null for one store's view or the Yearly period). */
    income?: number | null;
    prev_income?: number | null;
    /** Income − spending. */
    saved?: number | null;
    prev_saved?: number | null;
    savings_rate?: number | null;
  };
  categories: BreakdownCategory[];
  matrix: {
    months: string[];
    has_data: boolean[];
    totals: number[];
    income?: (number | null)[];
    saved?: (number | null)[];
    rows: { category: string; values: number[]; total: number }[];
  };
}

export const fetchBreakdown = async (params: { start?: string; end?: string; store?: string; months?: number; yearly?: string }) => {
  const response = await api.get<BreakdownData>('/breakdown', { params });
  return response.data;
};

export const updateItemCategories = async (itemNames: string[], newCategory: string) => {
  const response = await api.patch<{ success: boolean; updated: number; requested: number }>('/items/category/bulk', {
    item_names: itemNames,
    new_category: newCategory,
  });
  return response.data;
};

// ---- Records › Transactions (Rocket Money) --------------------------------

export interface TransactionItem {
  id?: number;
  name: string;
  qty: number;
  amount: number;
  category: string | null;
  note?: string | null;
}

export interface Transaction {
  id: number;
  date: string;
  amount: number;
  name: string;
  rm_name: string;
  renamed: boolean;
  note: string | null;
  rm_note: string | null;
  category: string;
  account: string | null;
  institution: string | null;
  description: string | null;
  status: 'spending' | 'transfer' | 'ignored' | 'covered';
  status_label: string;
  yearly: boolean;
  items: TransactionItem[];
  items_total: number;
  /** Stored photo of the receipt, if added from one. */
  receipt?: string | null;
  /** Added from a photo and not yet matched by a Rocket Money import. */
  from_photo?: boolean;
}

export const fetchTransactions = async (params: { q?: string; month?: string; status?: string; limit?: number; offset?: number }) =>
  (await api.get<{ total: number; transactions: Transaction[] }>('/transactions', { params })).data;
export const fetchTransaction = async (id: number) => (await api.get<Transaction>(`/transactions/${id}`)).data;
export const updateTransaction = async (id: number, patch: { name?: string; note?: string }) =>
  (await api.patch<Transaction>(`/transactions/${id}`, patch)).data;
export const saveTransactionItems = async (id: number, items: TransactionItem[]) =>
  (await api.put<Transaction>(`/transactions/${id}/items`, { items })).data;

/** Rename an item from imported orders (every purchase of it); an empty name goes back to the imported one. */
export const renameItem = async (original: string, name: string) =>
  (await api.put<{ original: string; name: string }>('/items/rename', { original, name })).data;

/** Rename every purchase shown as ``name``: imported order items, bank charges and typed-in items. */
export const renameItemEverywhere = async (name: string, newName: string) =>
  (await api.put<{ order_items: number; transactions: number; transaction_items: number }>('/items/rename-all', { name, new_name: newName })).data;

/** Note on one purchase line (empty removes it). Bank charges: item_id for a typed-in item, else the charge itself. */
export const setItemNote = async (body: { order_id: string; item_name: string; item_id?: number | null; note: string }) =>
  (await api.put<{ order_id: string; note: string | null }>('/items/note', body)).data;

/** Your note about an item as a whole (shown at the top of its page). */
export const fetchItemPageNote = async (name: string) =>
  (await api.get<{ name: string; note: string | null }>('/items/page-note', { params: { name } })).data.note;
export const saveItemPageNote = async (name: string, note: string) =>
  (await api.put<{ name: string; note: string | null }>('/items/page-note', { name, note })).data.note;

export interface BudgetRowData {
  category: string;
  budget: number;
  spent: number;
  left: number;
  pct: number | null;
  sources: { category: string; spent: number }[];
  history: { month: string; spent: number }[];
  avg: number | null;
}
export interface BudgetData {
  month: string;
  is_current: boolean;
  day: number;
  days: number;
  total_budget: number;
  total_spent: number;
  total_left: number;
  rows: BudgetRowData[];
  categories: { category: string; budget: string; mapped: boolean; recent: number }[];
  history_months: string[];
  has_data: boolean;
}
export const fetchBudgets = async (month?: string) =>
  (await api.get<BudgetData>('/budgets', { params: month ? { month } : {} })).data;
export const saveBudgets = async (budgets: { category: string; amount: number }[]) =>
  (await api.put('/budgets', { budgets })).data;
export const setBudgetMapping = async (category: string, budget: string | null) =>
  (await api.put('/budgets/map', { category, budget })).data;

// ---- Add transactions from a photo ----------------------------------------
export interface ScanMatch {
  id: number;
  date: string;
  name: string;
  amount: number;
  account: string;
  category: string | null;
  items: number;
  from_photo: boolean;
  days_off: number;
}
export interface ScannedTxn {
  date: string;
  date_read: boolean;
  merchant: string;
  amount: number;
  category: string | null;
  items: { name: string; qty: number; amount: number; category: string | null }[];
  note: string;
  matches: ScanMatch[];
}
export interface ScanResult {
  kind: 'receipt' | 'statement' | 'other';
  receipt: string;
  transactions: ScannedTxn[];
  categories: string[];
}
export const startScan = async (file: Blob, name: string) => {
  const form = new FormData();
  form.append('file', file, name);
  return (await api.post<{ job: string }>('/scan', form)).data.job;
};
export const pollScan = async (job: string) =>
  (await api.get<{ status: 'reading' | 'done' | 'error'; seconds: number; result: ScanResult | null; error: string | null }>(`/scan/jobs/${job}`)).data;
export interface ScanCommitTxn {
  action: 'new' | 'attach' | 'skip';
  txn_id?: number;
  date?: string;
  merchant?: string;
  amount?: number;
  category?: string | null;
  note?: string;
  items?: { name: string; qty: number; amount: number; category: string | null }[];
}
export const commitScan = async (receipt: string, transactions: ScanCommitTxn[]) =>
  (await api.post<{ added: number[]; attached: number[] }>('/scan/commit', { receipt, transactions })).data;
/** A stored receipt photo as an object URL (the API needs the key header, so no plain <img src>). */
export const receiptUrl = async (name: string) =>
  URL.createObjectURL((await api.get<Blob>(`/receipts/${name}`, { responseType: 'blob' })).data);

/** Add income yourself (amount positive). */
export const addIncome = async (body: { date: string; name: string; amount: number; note?: string }) =>
  (await api.post<{ id: number }>('/income', body)).data;
/** Delete a transaction you added (income typed in, or from a photo). */
export const deleteTransaction = async (id: number) => (await api.delete(`/transactions/${id}`)).data;

export interface TrashedTransaction {
  id: number;
  date: string;
  name: string;
  amount: number;
  category: string | null;
  deleted: string;
  purge_on: string;
  days_left: number;
  item_count: number;
  from_photo: boolean;
}
export const fetchTrash = async () => (await api.get<{ days: number; transactions: TrashedTransaction[] }>('/transactions/trash')).data;
export const restoreTransaction = async (id: number) => (await api.post(`/transactions/trash/${id}/restore`)).data;
export const purgeTransaction = async (id: number) => (await api.delete(`/transactions/trash/${id}`)).data;
export const emptyTrash = async () => (await api.delete<{ purged: number }>('/transactions/trash')).data;
