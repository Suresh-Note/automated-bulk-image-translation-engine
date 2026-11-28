import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: process.env.IMAGE_TRANSLATE_DOCKER_BUILD === "true" ? "standalone" : undefined,
  allowedDevOrigins: ["localhost", "127.0.0.1"],
  devIndicators: false,
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    root: __dirname,
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
