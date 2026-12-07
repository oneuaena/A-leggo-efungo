import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "A-leggo Efango",
  description: "Justice belongs to everyone. 正义属于每一个人。",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
