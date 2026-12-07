#if os(macOS)
import SwiftUI

/// The Mac's call window: ringing, then the conversation.
struct MacCallView: View {
    @EnvironmentObject private var calls: CallManager
    @Environment(\.dismissWindow) private var dismissWindow

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "house.fill")
                .font(.system(size: 40))
                .foregroundStyle(.orange)
            Text(calls.activeCaller ?? "No call")
                .font(.title2.bold())
            Text(status).foregroundStyle(.secondary)

            if !calls.transcript.isEmpty {
                ScrollView {
                    VStack(alignment: .leading, spacing: 8) {
                        ForEach(calls.transcript) { line in
                            HStack(alignment: .top) {
                                Image(systemName: line.role == "user" ? "person.fill" : "house.fill")
                                    .foregroundStyle(line.role == "user" ? .blue : .orange)
                                Text(line.text)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 220)
            }

            HStack(spacing: 24) {
                if calls.phase == .ringing {
                    roundButton("Decline", "phone.down.fill", .red) { calls.decline() }
                    roundButton("Answer", "phone.fill", .green) { calls.answer() }
                } else if calls.phase != nil {
                    Toggle(isOn: $calls.muted) { Label("Mute", systemImage: "mic.slash.fill") }
                        .toggleStyle(.button)
                    roundButton("Hang up", "phone.down.fill", .red) { calls.endActiveCall() }
                }
            }
        }
        .padding(24)
        .frame(width: 340)
        .onChange(of: calls.phase == nil) { _, ended in
            if ended { dismissWindow(id: CallWindowID.value) }
        }
    }

    private var status: String {
        switch calls.phase {
        case .ringing: return "Incoming call"
        case .connecting: return "Connecting…"
        case .active: return "Connected"
        case nil: return ""
        }
    }

    private func roundButton(_ title: String, _ icon: String, _ color: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Label(title, systemImage: icon)
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
        }
        .buttonStyle(.borderedProminent)
        .tint(color)
        .controlSize(.large)
    }
}
#endif
