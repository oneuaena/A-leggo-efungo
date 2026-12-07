import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#1c2430",
        paper: "#f4f6f8",
        line: "#d5dde5",
        navy: "#1f3a5f",
      },
    },
  },
  plugins: [],
};

export default config;
