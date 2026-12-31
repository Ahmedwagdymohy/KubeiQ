/** A list with `saved` in the place of the entry it replaces, or at its end when it is new. */
export function upsert<T>(list: T[] | undefined, saved: T, same: (entry: T) => boolean): T[] | undefined {
  if (!list) return list;
  return list.some(same) ? list.map((entry) => (same(entry) ? saved : entry)) : [...list, saved];
}
