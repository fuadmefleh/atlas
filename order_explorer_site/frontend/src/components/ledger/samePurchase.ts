import type { Item } from '../../api';

/** Whether two rows are the same purchase line (what a note is attached to). */
export const samePurchase = (a: Item, b: Item) =>
  a.order_id === b.order_id &&
  (a.item_id ?? null) === (b.item_id ?? null) &&
  (a.original_name ?? a.name) === (b.original_name ?? b.name);
