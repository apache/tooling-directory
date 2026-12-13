// How the pages ask the directory's API, and how they read what it answers.

/** The init for a request whose answer, and whose body if it has one, is json: `Content-Type` goes on exactly the
 * requests that carry a body. */
export function jsonRequest(method: string, body?: unknown): RequestInit {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (body === undefined) {
    return { method, headers };
  }
  headers['Content-Type'] = 'application/json';
  return { method, headers, body: JSON.stringify(body) };
}

/** What a refusal says, in the server's words: the API answers an error as plain text (asfauthz), headed by its
 * status, which the page has already said. */
export async function refusal(response: Response): Promise<string> {
  const text = (await response.text()).trim();
  return text.replace(/^\d{3} [^:]+: /, '') || `${response.status} ${response.statusText}`.trim();
}

/** The json of an answer the page can do without: undefined where it was refused or never arrived. */
export async function optional<T>(asking: () => Promise<Response>): Promise<T | undefined> {
  try {
    const response = await asking();
    return response.ok ? ((await response.json()) as T) : undefined;
  } catch {
    return undefined;
  }
}
