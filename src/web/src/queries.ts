import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api, setToken } from "./api";
import type { Session } from "./types";

export const sessionKey = ["session"];
export const meKey = ["me"];
export const leaderboardKey = ["leaderboard"];
export const roundsKey = ["rounds"];
export const lobbiesKey = ["lobbies"];
const ROUNDS_PAGE = 20;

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

export function useRounds(enabled: boolean, mode = "") {
  return useInfiniteQuery({
    queryKey: [...roundsKey, mode],
    queryFn: ({ pageParam }) => api.rounds(pageParam, mode),
    initialPageParam: "",
    getNextPageParam: (last) =>
      last.rounds.length < ROUNDS_PAGE ? undefined : last.rounds.at(-1)?.round_id,
    placeholderData: keepPreviousData,
    enabled,
  });
}

export function useLeaderboard(enabled: boolean, mode = "duel", difficulty = "") {
  return useQuery({
    queryKey: [...leaderboardKey, mode, difficulty],
    queryFn: () => api.leaderboard(mode, difficulty),
    placeholderData: keepPreviousData,
    enabled,
  });
}

export function useLobbies(enabled: boolean) {
  return useQuery({
    queryKey: lobbiesKey,
    queryFn: api.lobbies,
    enabled,
    staleTime: 0,
  });
}

export function useCreateLobby() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (difficulty: string) => api.createLobby(difficulty),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: lobbiesKey }),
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
    onSuccess: (body) => {
      storeSession(queryClient, body);
      void queryClient.invalidateQueries({ queryKey: leaderboardKey });
    },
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
      queryClient.removeQueries({ queryKey: roundsKey });
      queryClient.removeQueries({ queryKey: lobbiesKey });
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

export function useCredentials() {
  return useMutation({ mutationFn: (gameId: string) => api.credentials(gameId) });
}
