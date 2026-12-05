import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../common.dart';
import '../../common/widgets/dialog.dart';
import '../../consts.dart';
import '../../desktop/pages/desktop_home_page.dart' show setPasswordDialog;
import '../../models/platform_model.dart';
import '../../models/server_model.dart';

/// The person's choice of who can join this phone, as one word for the card.
String joinChoiceLabel(String approveMode) {
  switch (approveMode) {
    case 'click':
      return translate('Ask me each time');
    case 'password':
      return translate('With a password');
    default:
      return translate('Ask me or a password');
  }
}

/// Where this device takes sessions: "Ready on <ID server>" only once the ID server answered its registration; "Ready on the
/// tailnet" while only the direct listener runs, which is no proof the ID server is reached.
String readyLabel(ServerModel model) {
  final host = model.idServerHost;
  if (model.idServerReady) {
    final on = host.isEmpty ? translate('the ID server') : host;
    return model.tailnetReady
        ? '${translate('Ready on')} $on ${translate('and on the tailnet')}'
        : '${translate('Ready on')} $on';
  }
  if (host.isEmpty) return translate('Ready on the tailnet');
  return '${translate('Ready on the tailnet')}. $host ${translate('has not answered, so this device cannot be reached by its ID there')}';
}

/// Opens the join settings page: the Share screen's own settings, one page instead of a popup menu.
void openJoinSettings(BuildContext context) {
  Navigator.push(
      context, MaterialPageRoute(builder: (_) => const JoinSettingsPage()));
}

/// Who can join this phone, its passwords and its ID, on one page. Every row acts on its tap and shows the new value at once.
class JoinSettingsPage extends StatefulWidget {
  const JoinSettingsPage({Key? key}) : super(key: key);

  @override
  State<JoinSettingsPage> createState() => _JoinSettingsPageState();
}

class _JoinSettingsPageState extends State<JoinSettingsPage> {
  bool _permanentSet = false;

  @override
  void initState() {
    super.initState();
    _readPermanentSet();
  }

  Future<void> _readPermanentSet() async {
    final set =
        (await bind.mainGetCommon(key: 'permanent-password-set')) == 'true';
    if (mounted) setState(() => _permanentSet = set);
  }

  Future<void> _setWho(String who) async {
    final model = gFFI.serverModel;
    await model.setApproveMode(who == 'both' ? defaultOptionApproveMode : who);
    await model.updatePasswordModel();
  }

  Future<void> _setVerification(String method) async {
    await gFFI.serverModel.setVerificationMethod(method);
    await gFFI.serverModel.updatePasswordModel();
  }

  Future<void> _setOneTime(bool on) async {
    if (on) {
      await _setVerification(
          _permanentSet ? kUseBothPasswords : kUseTemporaryPassword);
      return;
    }
    if (_permanentSet || isChangePermanentPasswordDisabled()) {
      await _setVerification(kUsePermanentPassword);
      return;
    }
    // Turning the one-time password off leaves only the permanent one, so it must exist first.
    setPasswordDialog(notEmptyCallback: () async {
      await _readPermanentSet();
      await _setVerification(kUsePermanentPassword);
    });
  }

  void _setPermanent() {
    setPasswordDialog(notEmptyCallback: _readPermanentSet);
  }

  Future<void> _setLength(String length) async {
    await bind.mainSetOption(key: 'temporary-password-length', value: length);
    // updatePasswordModel makes a new one-time password when the length changed.
    await gFFI.serverModel.updatePasswordModel();
  }

  Future<void> _switchNumeric() async {
    await gFFI.serverModel.switchAllowNumericOneTimePassword();
    await gFFI.serverModel.updatePasswordModel();
  }

  Widget _section(String title) => Padding(
        padding: const EdgeInsets.fromLTRB(16, 20, 16, 4),
        child: Text(translate(title),
            style: TextStyle(
                fontWeight: FontWeight.bold,
                color: Theme.of(context).colorScheme.primary)),
      );

  @override
  Widget build(BuildContext context) {
    return ChangeNotifierProvider.value(
      value: gFFI.serverModel,
      child: Consumer<ServerModel>(builder: (context, model, _) {
        final mode = model.approveMode;
        final who =
            (mode == 'click' || mode == 'password') ? mode : 'both';
        final whoFixed = isOptionFixed(kOptionApproveMode);
        final passwordsOn = who != 'click';
        final method = model.verificationMethod;
        final oneTime = method != kUsePermanentPassword;
        final numericFixed = isOptionFixed(kOptionAllowNumericOneTimePassword);
        final idWaiting = !model.idServerReady;

        Widget whoTile(String value, String title, String subtitle) =>
            RadioListTile<String>(
              key: ValueKey('join-who-$value'),
              value: value,
              groupValue: who,
              title: Text(translate(title)),
              subtitle: Text(translate(subtitle)),
              onChanged: whoFixed ? null : (v) => _setWho(v!),
            );

        return Scaffold(
          appBar: AppBar(title: Text(translate('Join settings'))),
          body: ListView(children: [
            _section('Who can join'),
            whoTile('click', 'Ask me each time',
                'Every join waits for your tap. Rig\'s ID-only join needs this or Both.'),
            whoTile('password', 'With a password',
                'Anyone with the password joins with no tap.'),
            whoTile('both', 'Both',
                'You tap to let someone in, or they type the password.'),
            if (whoFixed)
              ListTile(
                  dense: true,
                  title: Text(translate('This build fixes who can join.'))),
            _section('Password'),
            if (!passwordsOn)
              ListTile(
                  dense: true,
                  leading: const Icon(Icons.info_outline),
                  title: Text(translate(
                      'Passwords are off: every join waits for your tap.'))),
            if (!isChangePermanentPasswordDisabled())
              ListTile(
                key: const ValueKey('join-permanent'),
                enabled: passwordsOn,
                title: Text(translate('Permanent password')),
                subtitle: Text(translate(_permanentSet ? 'Set' : 'Not set')),
                trailing: Text(translate(_permanentSet ? 'Change' : 'Set')),
                onTap: _setPermanent,
              ),
            SwitchListTile(
              key: const ValueKey('join-one-time'),
              value: oneTime,
              title: Text(translate('One-time password')),
              subtitle: Text(translate(oneTime
                  ? 'A new password each session, shown on the Share screen.'
                  : 'Off: only the permanent password works.')),
              onChanged: passwordsOn ? _setOneTime : null,
            ),
            ListTile(
              key: const ValueKey('join-length'),
              enabled: passwordsOn && oneTime,
              title: Text(translate('One-time password length')),
              trailing: Wrap(
                spacing: 6,
                children: ['6', '8', '10']
                    .map((l) => ChoiceChip(
                          key: ValueKey('join-length-$l'),
                          label: Text(l),
                          selected: model.temporaryPasswordLength == l,
                          onSelected: (passwordsOn && oneTime)
                              ? (_) => _setLength(l)
                              : null,
                        ))
                    .toList(),
              ),
            ),
            SwitchListTile(
              key: const ValueKey('join-numeric'),
              value: model.allowNumericOneTimePassword,
              title: Text(translate('Numbers only')),
              subtitle: Text(translate('The one-time password uses digits alone.')),
              onChanged: (passwordsOn && oneTime && !numericFixed)
                  ? (_) => _switchNumeric()
                  : null,
            ),
            if (!isChangeIdDisabled()) ...[
              _section('This device'),
              ListTile(
                key: const ValueKey('join-change-id'),
                enabled: !idWaiting,
                title: Text(translate('Change ID')),
                subtitle: Text(idWaiting
                    ? '${translate('Waits for the ID server')} ${model.idServerHost} ${translate('to answer: a new ID is registered there.')}'
                    : translate('Pick a new ID for this phone.')),
                onTap: changeIdDialog,
              ),
            ],
            const SizedBox(height: 24),
          ]),
        );
      }),
    );
  }
}

/// Local options for the one-time join default (rig_join_default_once).
const kRigJoinDefaultSet = 'rig-join-default-set';
const kRigJoinDefaultWas = 'rig-join-default-was';

/// Once per install on Android: a phone set to password-only gets Both, since Rig's ID-only join needs a tap, and the Share
/// screen's card says who can join now. Builds before 323481211 pinned approve-mode to password, so every Android phone ran
/// password-only whatever it stored. An upgraded phone that stored Both moves to Both silently, and its stored value cannot
/// tell it from a new install, so every install of this build shows the card once. kRigJoinDefaultWas holds the effective
/// previous value until the person dismisses the card.
Future<void> rigJoinDefaultOnce() async {
  if (!isAndroid) return;
  if (bind.mainGetLocalOption(key: kRigJoinDefaultSet) == 'Y') return;
  await bind.mainSetLocalOption(key: kRigJoinDefaultSet, value: 'Y');
  if (isOptionFixed(kOptionApproveMode)) return;
  if (await bind.mainGetOption(key: kOptionApproveMode) == 'password') {
    await gFFI.serverModel.setApproveMode(defaultOptionApproveMode);
    await gFFI.serverModel.updatePasswordModel();
  }
  await bind.mainSetLocalOption(key: kRigJoinDefaultWas, value: 'password');
}

/// The card's sentence for the approve mode the phone runs now.
String rigJoinNowSentence(String approveMode) {
  switch (approveMode) {
    case 'click':
      return translate('Who can join is now Ask me each time: anyone with your ID can ask, and nothing joins without your tap.');
    case 'password':
      return translate('Who can join is With a password: only someone who types your password joins.');
    default:
      return translate('Who can join is now Both: anyone with your ID can ask, and nothing joins without your tap or your password.');
  }
}

/// The Share screen's one-time card after rigJoinDefaultOnce: who can join now, Change and OK.
class RigJoinDefaultNotice extends StatefulWidget {
  const RigJoinDefaultNotice({Key? key}) : super(key: key);

  @override
  State<RigJoinDefaultNotice> createState() => _RigJoinDefaultNoticeState();
}

class _RigJoinDefaultNoticeState extends State<RigJoinDefaultNotice> {
  Future<void> _dismiss() async {
    await bind.mainSetLocalOption(key: kRigJoinDefaultWas, value: '');
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final was = bind.mainGetLocalOption(key: kRigJoinDefaultWas);
    if (was.isEmpty) return const SizedBox.shrink();
    return Card(
      key: const ValueKey('rig-join-default-notice'),
      margin: const EdgeInsets.fromLTRB(16, 12, 16, 0),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 12, 8, 4),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(rigJoinNowSentence(bind.mainGetOptionSync(key: kOptionApproveMode))),
          Row(mainAxisAlignment: MainAxisAlignment.end, children: [
            TextButton(
                onPressed: () async {
                  await _dismiss();
                  if (context.mounted) openJoinSettings(context);
                },
                child: Text(translate('Change'))),
            TextButton(onPressed: _dismiss, child: Text(translate('OK'))),
          ]),
        ]),
      ),
    );
  }
}
