import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api, setToken } from "./api";
import type { Sdp, Session } from "./types";

export const sessionKey = ["session"];
export const meKey = ["me"];
export const leaderboardKey = ["leaderboard"];

export function useSession() {
  return useQuery({
    queryKey: sessionKey,
    queryFn: async () => {
      const body = await api.refresh();
      setToken(body.access_token);
      return body;
    },
    staleTime: Infinity,
  });
}

export function useMe(enabled: boolean) {
  return useQuery({
    queryKey: meKey,
    queryFn: api.me,
    enabled,
  });
}

export function useLeaderboard(enabled: boolean) {
  return useQuery({
    queryKey: leaderboardKey,
    queryFn: api.leaderboard,
    enabled,
  });
}

export function useFrame(url: string | null | undefined) {
  return useQuery({
    queryKey: ["frame", url],
    queryFn: () => api.frame(url || ""),
    enabled: Boolean(url),
  });
}

export function useOutline(url: string | null | undefined) {
  return useQuery({
    queryKey: ["outline", url],
    queryFn: () => api.outline(url || ""),
    enabled: Boolean(url),
  });
}

function storeSession(queryClient: QueryClient, body: Session) {
  setToken(body.access_token);
  queryClient.setQueryData(sessionKey, body);
  // The cached profile belongs to whoever was signed in before, and it overrides the session in the UI.
  const { access_token: _token, ...profile } = body;
  queryClient.setQueryData(meKey, profile);
  void queryClient.invalidateQueries({ queryKey: meKey });
}

export function useLogin() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ email, password }: { email: string; password: string }) => api.login(email, password),
    onSuccess: (body) => storeSession(queryClient, body),
  });
}

export function useRegister() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ email, password, name }: { email: string; password: string; name: string }) =>
      api.register(email, password, name),
    onSuccess: (body) => storeSession(queryClient, body),
  });
}

export function useGuest() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.guest,
    onSuccess: (body) => storeSession(queryClient, body),
  });
}

export function useLogout() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.logout,
    onSettled: () => {
      setToken("");
      queryClient.setQueryData(sessionKey, null);
      queryClient.removeQueries({ queryKey: meKey });
      queryClient.removeQueries({ queryKey: leaderboardKey });
      queryClient.removeQueries({ queryKey: ["frame"] });
      queryClient.removeQueries({ queryKey: ["outline"] });
    },
  });
}

export function useJoinQueue() {
  return useMutation({ mutationFn: api.queue });
}

export function useLeaveQueue() {
  return useMutation({ mutationFn: api.leaveQueue });
}

export function useSolo() {
  return useMutation({ mutationFn: (difficulty: string) => api.solo(difficulty) });
}

export function useOffer() {
  return useMutation({ mutationFn: ({ gameId, sdp }: { gameId: string; sdp: Sdp }) => api.offer(gameId, sdp) });
}

export function useAnswer() {
  return useMutation({ mutationFn: ({ gameId, sdp }: { gameId: string; sdp: Sdp }) => api.answer(gameId, sdp) });
}
