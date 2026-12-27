// One-time line for the login screen after the account is deleted (spec/ui.md "More fixes": "Your account is deleted.").
// In memory only: set just before sign-out, read and cleared by the login screen.
import { create } from 'zustand';

interface AccountNoticeState {
  notice: string | null;
  setNotice: (n: string | null) => void;
}

export const useAccountNotice = create<AccountNoticeState>()((set) => ({
  notice: null,
  setNotice: (notice) => set({ notice }),
}));
