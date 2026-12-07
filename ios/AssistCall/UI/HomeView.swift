import SwiftUI

struct HomeView: View {
    @EnvironmentObject private var state: AppState
    @EnvironmentObject private var calls: CallManager

    var body: some View {
        Form {
            Section("Home Assistant") {
                LabeledContent("Server", value: state.session?.baseURL.host() ?? "")
                LabeledContent("Status", value: state.registration)
                TextField("Name in Home Assistant", text: $state.deviceName)
                    .onSubmit { Task { await state.register() } }
            }

            if !state.microphoneAllowed {
                Section {
                    Button("Allow microphone") { Task { await state.requestMicrophone() } }
                } footer: {
                    Text("Needed so Home Assistant can hear your answers.")
                }
            }

            if let caller = calls.activeCaller {
                Section("On a call with \(caller)") {
                    Button("Hang up", role: .destructive) { calls.endActiveCall() }
                }
            }

            if !calls.transcript.isEmpty {
                Section("Last call") {
                    ForEach(calls.transcript) { line in
                        HStack(alignment: .top) {
                            Image(systemName: line.role == "user" ? "person.fill" : "house.fill")
                                .foregroundStyle(line.role == "user" ? .blue : .orange)
                            Text(line.text)
                        }
                    }
                }
            }

            Section {
                Button("Register again") { Task { await state.register() } }
                Button("Sign out", role: .destructive) { Task { await state.signOut() } }
            } footer: {
                Text("Use the \"Test call\" button on this phone's device page in Home Assistant to try it.")
            }
        }
        .navigationTitle("Assist Call")
    }
}
