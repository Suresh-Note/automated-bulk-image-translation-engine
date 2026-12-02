# Image Translate frontend

Next.js serves the translation workspace, the admin dashboard, and the same-origin API routes. Start the backend first and use the project-root `.env` for settings. See the [project workflow](../README.md) for setup, authentication, and image processing.

Run these commands from the project root on Windows. On Linux, use `npm` in place of `npm.cmd`.

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run dev
```

Open [the workspace](http://127.0.0.1:3000).

```powershell
npm.cmd --prefix frontend run lint
npm.cmd --prefix frontend run test
npm.cmd --prefix frontend run build
npm.cmd --prefix frontend run start
```

Run the production server after the build with the development server stopped.
