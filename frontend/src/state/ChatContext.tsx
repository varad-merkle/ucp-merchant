/**
 * Conversation state.
 *
 * `send` is the single way anything enters the conversation. Buttons inside
 * product, cart and checkout cards call it too, so clicking "Add to cart" is
 * recorded as a user turn exactly as if it had been typed — the transcript
 * stays a complete record of the session.
 */

import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'

import { AgentError, api } from '../lib/api'
import type { ChatState, Message } from '../lib/types'

const WELCOME: Message = {
  id: 'welcome',
  role: 'assistant',
  blocks: [
    {
      type: 'text',
      text:
        "Hi! I'm the shopping assistant for **SingOn**. Tell me what you're " +
        "looking for and I'll pull it from the merchant's live catalog over UCP.",
    },
  ],
}

const OPENING_SUGGESTIONS = [
  'Power bank under Rs 5,000',
  'Wireless earbuds',
  'Earbuds between Rs 2,000 and Rs 4,000',
  'What can the merchant do?',
]

type ChatContextValue = {
  messages: Message[]
  suggestions: string[]
  state: ChatState
  sending: boolean
  exchangeTick: number
  send: (text: string) => void
  newChat: () => void
}

const ChatContext = createContext<ChatContextValue | null>(null)

const EMPTY_STATE: ChatState = {
  cart_count: 0,
  cart_subtotal: 0,
  checkout_id: null,
  order_id: null,
}

export function ChatProvider({ children }: { children: ReactNode }) {
  const [messages, setMessages] = useState<Message[]>([WELCOME])
  const [suggestions, setSuggestions] = useState<string[]>(OPENING_SUGGESTIONS)
  const [state, setState] = useState<ChatState>(EMPTY_STATE)
  const [sending, setSending] = useState(false)
  const [exchangeTick, setExchangeTick] = useState(0)

  const sessionId = useRef<string | null>(null)
  const counter = useRef(0)
  const inFlight = useRef(false)

  const send = useCallback((raw: string) => {
    const text = raw.trim()
    // One turn at a time: the agent's session state is not reentrant, and
    // overlapping turns would interleave cart mutations.
    if (!text || inFlight.current) return

    inFlight.current = true
    setSending(true)
    setSuggestions([])

    const turn = ++counter.current
    const pendingId = `a${turn}`
    setMessages((current) => [
      ...current,
      { id: `u${turn}`, role: 'user', text },
      { id: pendingId, role: 'assistant', pending: true },
    ])

    void (async () => {
      try {
        const reply = await api.chat(text, sessionId.current)
        sessionId.current = reply.session_id
        setMessages((current) =>
          current.map((message) =>
            message.id === pendingId
              ? { id: pendingId, role: 'assistant', blocks: reply.blocks }
              : message,
          ),
        )
        setSuggestions(reply.suggestions)
        setState(reply.state)
      } catch (error) {
        const text =
          error instanceof AgentError
            ? error.message
            : 'Something went wrong talking to the agent.'
        setMessages((current) =>
          current.map((message) =>
            message.id === pendingId
              ? {
                  id: pendingId,
                  role: 'assistant',
                  failed: true,
                  blocks: [{ type: 'notice', tone: 'error', text }],
                }
              : message,
          ),
        )
        setSuggestions(['Try again'])
      } finally {
        setExchangeTick((tick) => tick + 1)
        inFlight.current = false
        setSending(false)
      }
    })()
  }, [])

  const newChat = useCallback(() => {
    sessionId.current = null
    counter.current = 0
    setMessages([WELCOME])
    setSuggestions(OPENING_SUGGESTIONS)
    setState(EMPTY_STATE)
  }, [])

  const value = useMemo(
    () => ({ messages, suggestions, state, sending, exchangeTick, send, newChat }),
    [messages, suggestions, state, sending, exchangeTick, send, newChat],
  )

  return <ChatContext.Provider value={value}>{children}</ChatContext.Provider>
}

export function useChat(): ChatContextValue {
  const context = useContext(ChatContext)
  if (!context) throw new Error('useChat must be used inside <ChatProvider>')
  return context
}
