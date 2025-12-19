import { create } from 'zustand'

interface AnnouncementStore {
  message: string | null
  setMessage: (message: string | null) => void
}

export const useAnnouncementStore = create<AnnouncementStore>((set) => ({
  message: null,
  setMessage: (message) => set({ message }),
}))
