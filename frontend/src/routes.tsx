import { Navigate, type RouteObject } from "react-router";
import { NotFound, PanelLayout } from "./PanelLayout";
import { BoardView } from "./views/BoardView";
import { AuditView } from "./views/AuditView";
import { ChatView } from "./views/ChatView";
import { MachinesView } from "./views/MachinesView";
import { ProjectDetailView } from "./views/ProjectDetailView";
import { ProjectsView } from "./views/ProjectsView";
import { ReviewQueue } from "./views/project/ReviewQueue";
import { ActionPoliciesView } from "./views/ActionPoliciesPanel";
import { SessionDetailView } from "./views/SessionDetailView";
import { SettingsView } from "./views/SettingsView";
import { TaskDetailView } from "./views/TaskDetailView";
import { TasksView } from "./views/TasksView";

/**
 * The panel's routes. A function so the layout can be given `onLoggedOut`;
 * the browser router (App) and the test router (renderWithProviders) share it.
 */
export function panelRoutes(onLoggedOut: () => void): RouteObject[] {
  return [
    {
      element: <PanelLayout onLoggedOut={onLoggedOut} />,
      children: [
        { path: "/", element: <Navigate to="/sessions" replace /> },
        { path: "/sessions", element: <BoardView /> },
        { path: "/sessions/:sessionId", element: <SessionDetailView /> },
        { path: "/tasks", element: <TasksView /> },
        { path: "/tasks/:taskId", element: <TaskDetailView /> },
        { path: "/machines", element: <MachinesView /> },
        { path: "/projects", element: <ProjectsView /> },
        { path: "/projects/:slug", element: <ProjectDetailView /> },
        { path: "/review", element: <ReviewQueue /> },
        // One optional segment: starting a conversation keeps the page mounted.
        { path: "/chat/:conversationId?", element: <ChatView /> },
        { path: "/audit", element: <AuditView /> },
        { path: "/settings", element: <SettingsView /> },
        // Settings -> Actions on its own (the hard-floor tooltips point here).
        { path: "/settings/actions", element: <ActionPoliciesView /> },
        { path: "*", element: <NotFound /> },
      ],
    },
  ];
}
