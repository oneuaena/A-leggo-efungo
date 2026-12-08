"use client";

import { useRef, useState } from "react";

type LocalFileRelayProps = {
  onFiles: (files: File[]) => void | Promise<void>;
  disabled?: boolean;
  status?: string;
  willUploadOnFirstMessage?: boolean;
};

/**
 * Explicit browser-mediated file handoff. The app only receives files that the
 * user picks in the native file chooser or drops on this component.
 */
export function LocalFileRelay({ onFiles, disabled = false, status, willUploadOnFirstMessage = false }: LocalFileRelayProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  function sendFiles(files: FileList | null) {
    if (!files?.length || disabled) return;
    void onFiles(Array.from(files));
    if (inputRef.current) inputRef.current.value = "";
  }

  return (
    <div className="space-y-2">
      <div
        onDragEnter={(event) => {
          event.preventDefault();
          if (!disabled) setDragging(true);
        }}
        onDragOver={(event) => {
          event.preventDefault();
          if (event.dataTransfer) event.dataTransfer.dropEffect = disabled ? "none" : "copy";
        }}
        onDragLeave={(event) => {
          if (event.currentTarget === event.target) setDragging(false);
        }}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          sendFiles(event.dataTransfer.files);
        }}
        className={`rounded-xl border border-dashed px-4 py-4 text-center transition ${
          disabled
            ? "cursor-not-allowed border-slate-200 bg-slate-50 opacity-60"
            : dragging
              ? "border-indigo-500 bg-indigo-50"
              : "border-slate-300 bg-white hover:border-indigo-400 hover:bg-slate-50"
        }`}
      >
        <div className="mx-auto mb-2 flex h-9 w-9 items-center justify-center rounded-full bg-indigo-50 text-indigo-700" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" className="h-5 w-5" stroke="currentColor" strokeWidth="1.7">
            <path strokeLinecap="round" strokeLinejoin="round" d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M5 14.5v3A2.5 2.5 0 0 0 7.5 20h9a2.5 2.5 0 0 0 2.5-2.5v-3" />
          </svg>
        </div>
        <p className="text-sm font-medium text-slate-800">
          {willUploadOnFirstMessage ? "先选材料，发送首句时一起上传" : "把文件交给本案的机器人"}
        </p>
        <p className="mt-1 text-xs text-slate-500">
          {willUploadOnFirstMessage
            ? "拖放或从你的电脑选择；材料暂存在此聊天，发送首句时上传"
            : "拖放到这里，或从你的电脑选择文件"}
        </p>
        <label
          className={`mt-3 inline-flex cursor-pointer items-center rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 shadow-sm hover:bg-slate-50 ${
            disabled ? "pointer-events-none opacity-50" : ""
          }`}
        >
          选择文件
          <input
            ref={inputRef}
            type="file"
            multiple
            accept=".md,.txt,.pdf,.docx,.xlsx,.csv,.tsv,.json,.png,.jpg,.jpeg,.tif,.tiff,.webp,.bmp,.heic,.heif"
            className="sr-only"
            disabled={disabled}
            onChange={(event) => sendFiles(event.currentTarget.files)}
          />
        </label>
      </div>
      <p className="text-[11px] leading-relaxed text-slate-500">
        {willUploadOnFirstMessage
          ? "只有你明确选择或拖入的文件会随首条消息上传到新案卷；应用不会扫描你电脑上的其他文件。"
          : "只有你明确选择或拖入的文件会上传到本案，供已启用的本案机器人查看；应用不会扫描你电脑上的其他文件。"}
      </p>
      {status && <p className="text-xs text-slate-600" role="status">{status}</p>}
    </div>
  );
}
