"use client";

import { useRef, useState } from "react";
import { ArrowUp, ChevronDown, Loader2 } from "lucide-react";

import { CHAT_MODELS } from "@/lib/models";

// ==========================================
// TYPES
// ==========================================

interface ChatComposerProps {
    onSend: (content: string) => Promise<void>;
    isSending: boolean;
    disabled?: boolean;
    model: string;
    onModelChange: (modelId: string) => void;
}

// ==========================================
// COMPONENT
// ==========================================

export default function ChatComposer({
    onSend,
    isSending,
    disabled = false,
    model,
    onModelChange,
}: ChatComposerProps) {

    const [message, setMessage] = useState("");
    const textareaRef = useRef<HTMLTextAreaElement>(null);

    // ======================================
    // SEND MESSAGE
    // ======================================

    const handleSend = async () => {
        const content = message.trim();

        if (!content || isSending || disabled) return;

        // Clear input immediately for a responsive experience
        setMessage("");

        if (textareaRef.current) {
            textareaRef.current.style.height = "auto";
        }

        try {
            await onSend(content);
        } catch {
            // Restore the message if sending fails
            setMessage(content);
        }

        textareaRef.current?.focus();
    };

    // ======================================
    // KEYBOARD HANDLING
    // ======================================

    const handleKeyDown = (
        e: React.KeyboardEvent<HTMLTextAreaElement>
    ) => {
        if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            void handleSend();
        }
    };

    // ======================================
    // TEXTAREA AUTO RESIZE
    // ======================================

    const handleChange = (
        e: React.ChangeEvent<HTMLTextAreaElement>
    ) => {
        setMessage(e.target.value);

        const textarea = e.target;

        textarea.style.height = "auto";
        textarea.style.height = `${Math.min(
            textarea.scrollHeight,
            160
        )}px`;
    };

    // ======================================
    // RENDER
    // ======================================

    return (
        <div className="shrink-0 border-t border-[#302B25] bg-[#141210] p-3">
            <div className="mx-auto max-w-3xl">

                {/* Unified Composer Card */}
                <div className="flex flex-col rounded-lg border border-[#40372D] bg-[#1D1915] px-3 pt-2.5 pb-2 transition focus-within:border-[#A8752D]">

                    {/* Top: Full-Width Scrollable Textarea */}
                    <textarea
                        ref={textareaRef}
                        value={message}
                        onChange={handleChange}
                        onKeyDown={handleKeyDown}
                        disabled={disabled}
                        rows={2}
                        placeholder={
                            disabled
                                ? "Loading conversation..."
                                : "Ask anything about your codebase..."
                        }
                        className="max-h-40 min-h-[44px] w-full resize-none overflow-y-auto bg-transparent text-xs leading-relaxed text-[#E8E2D9] outline-none placeholder:text-[#756D63] disabled:cursor-not-allowed"
                    />

                    {/* Bottom Toolbar: Model Selector (Left) + Send Button (Right) */}
                    <div className="mt-2 flex items-center justify-between gap-2 border-t border-[#302B25]/70 pt-2">

                        <div className="group relative inline-flex items-center">
                            <select
                                value={model}
                                onChange={(e) => onModelChange(e.target.value)}
                                disabled={disabled || isSending}
                                title="Select model"
                                className="max-w-[180px] cursor-pointer appearance-none truncate rounded-md border border-transparent bg-[#26211B]/70 py-1 pl-2 pr-6 text-[11px] font-medium tracking-tight text-[#D6A75F] outline-none transition hover:border-[#40372D] hover:bg-[#2C261F] focus:border-[#A8752D] disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                {CHAT_MODELS.map((m) => (
                                    <option
                                        key={m.id}
                                        value={m.id}
                                        className="bg-[#1D1915] text-[#E8E2D9]"
                                    >
                                        {m.label}
                                    </option>
                                ))}
                            </select>

                            <ChevronDown
                                size={12}
                                className="pointer-events-none absolute right-1.5 text-[#8A7F72] transition group-hover:text-[#D6A75F]"
                            />
                        </div>

                        <div className="flex items-center gap-2.5">
                            <span className="hidden text-[10px] text-[#756D63] sm:inline">
                                Enter to send · Shift + Enter for new line
                            </span>

                            <button
                                type="button"
                                onClick={() => void handleSend()}
                                disabled={
                                    !message.trim() ||
                                    isSending ||
                                    disabled
                                }
                                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[#F5A524] text-[#17130D] transition hover:bg-[#FFB83F] disabled:cursor-not-allowed disabled:bg-[#494036] disabled:text-[#827A70]"
                                title="Send message"
                            >
                                {isSending ? (
                                    <Loader2
                                        size={14}
                                        className="animate-spin"
                                    />
                                ) : (
                                    <ArrowUp size={16} />
                                )}
                            </button>
                        </div>

                    </div>
                </div>

            </div>
        </div>
    );
}