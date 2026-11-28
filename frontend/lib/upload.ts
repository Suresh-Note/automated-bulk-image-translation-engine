export type UploadImage = { file: File; path: string };
export type UploadSource = Iterable<UploadImage> | AsyncIterable<UploadImage>;

export function uploadKey({ file, path }: UploadImage) {
  return JSON.stringify([path, file.size, file.lastModified]);
}

export function selectedImages(files: Iterable<File>): UploadImage[] {
  return Array.from(files, (file) => ({ file, path: file.webkitRelativePath || file.name }));
}

async function* walkEntry(entry: FileSystemEntry): AsyncGenerator<UploadImage> {
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject));
    yield { file, path: entry.fullPath.replace(/^\//, "") || file.name };
  } else if (entry.isDirectory) {
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    let entries: FileSystemEntry[];
    do {
      entries = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
      for (const child of entries) yield* walkEntry(child);
    } while (entries.length);
  }
}

export function droppedImages(transfer: DataTransfer): UploadSource {
  // Capture the entries while the drop event can still read the drag data.
  const items = Array.from(transfer.items)
    .filter((item) => item.kind === "file")
    .map((item) => ({ entry: item.webkitGetAsEntry?.(), file: item.getAsFile() }));
  if (!items.some(({ entry }) => entry?.isDirectory)) return selectedImages(transfer.files);

  return (async function* () {
    for (const { entry, file } of items) {
      if (entry) yield* walkEntry(entry);
      else if (file) yield { file, path: file.name };
    }
  })();
}

const clipboardTypes = {
  "image/png": "png",
  "image/jpeg": "jpg",
  "image/webp": "webp",
} as const;

export async function* clipboardImages(): AsyncGenerator<UploadImage> {
  try {
    const items = await navigator.clipboard.read();
    for (const item of items) {
      const type = (Object.keys(clipboardTypes) as (keyof typeof clipboardTypes)[])
        .find((format) => item.types.includes(format));
      if (!type) continue;
      const data = await item.getType(type);
      const name = `pasted-image-${crypto.randomUUID().slice(0, 8)}.${clipboardTypes[type]}`;
      yield { file: new File([data], name, { type }), path: name };
    }
  } catch {
    throw new Error("Clipboard access is unavailable. Copy an image and press Ctrl+V or Command+V in this page.");
  }
}

export function uploadSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
