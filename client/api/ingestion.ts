// api/ingestion.ts
export async function testChunkFile(path: string, content: string) {
    const response = await fetch("http://localhost:8000/ingestion/chunks", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            // Include your auth token here if your FastAPI route requires authentication
        },
        body: JSON.stringify({
            path: path,
            content: content,
            max_lines: 50,     // Optional: override defaults if you want smaller chunks
            max_chars: 5000,
        }),
    });

    if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || "Failed to chunk file");
    }

    return await response.json();
}

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export type IndexStatusState = "idle" | "indexing" | "indexed" | "stale";

export interface RepositoryIndexStatus {
    status: IndexStatusState;
    changed_files: string[];
    total_files: number;
    indexed_files: number;
}

export async function getRepositoryIndexStatus(
    token: string,
    repoId: string,
    branch: string
): Promise<RepositoryIndexStatus> {
    const response = await fetch(
        `${API_URL}/ingestion/repositories/${encodeURIComponent(
            repoId
        )}/index-status?branch=${encodeURIComponent(branch)}`,
        {
            headers: {
                Authorization: `Bearer ${token}`,
            },
        }
    );

    if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(errorData.detail || "Failed to fetch index status");
    }

    return await response.json();
}

export async function startRepositoryIndexing(
    token: string,
    repoId: string,
    branch: string
): Promise<{ status: string; created: number }> {
    const response = await fetch(
        `${API_URL}/ingestion/repositories/${encodeURIComponent(
            repoId
        )}/index?branch=${encodeURIComponent(branch)}`,
        {
            method: "POST",
            headers: {
                Authorization: `Bearer ${token}`,
            },
        }
    );

    if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(errorData.detail || "Failed to start indexing");
    }

    return await response.json();
}