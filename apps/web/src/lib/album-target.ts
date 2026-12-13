// Only carry an opaque selection across a same-tab navigation. The destination
// still loads the authenticated album and must find the photo in that list.
let pending: { day: string; id: string; expires: number } | undefined;
export function rememberAlbumTarget(day: string, id: string) {
  pending = { day, id, expires: Date.now() + 30000 };
}
export function takeAlbumTarget(day: string) {
  const target = pending;
  pending = undefined;
  return target && target.day === day && target.expires >= Date.now() ? target.id : "";
}
