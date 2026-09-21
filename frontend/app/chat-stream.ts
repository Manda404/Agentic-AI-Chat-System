export type ProgressEvent = { stage: string; message: string };

// fetch supports authenticated POST streams; EventSource only supports GET.
export async function readChatStream<T>(
  body: ReadableStream<Uint8Array>,
  onProgress: (event: ProgressEvent) => void,
): Promise<T> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let boundary: number;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const lines = frame.split("\n");
        const event = lines.find((line) => line.startsWith("event:"))?.slice(6).trim();
        const raw = lines.filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).trimStart()).join("\n");
        if (!raw) continue; // heartbeat
        const data = JSON.parse(raw);
        if (event === "error") throw new Error(data.message || "Chat request failed.");
        if (event === "result") return data as T;
        if (event === "progress" && typeof data.stage === "string" && typeof data.message === "string") {
          onProgress(data);
        }
      }
      if (done) throw new Error("The connection ended before the answer arrived. Please try again.");
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
