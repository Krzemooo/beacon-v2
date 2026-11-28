import { Navigate, type RouteObject } from "react-router";
import { NotFound, PanelLayout } from "./PanelLayout";
import { BoardView } from "./views/BoardView";
import { MachinesView } from "./views/MachinesView";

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
        { path: "/machines", element: <MachinesView /> },
        { path: "*", element: <NotFound /> },
      ],
    },
  ];
}
