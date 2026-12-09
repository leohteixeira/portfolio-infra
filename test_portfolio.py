"""Recovery and deployment regression tests; no Docker daemon is required."""
import contextlib
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest import mock


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        self.g = runpy.run_path(str(Path(__file__).with_name('portfolio')))['main'].__globals__
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.g['CONFIG'] = Path(self.temp.name) / 'configuration'
        self.g['BACKUPS'] = Path(self.temp.name) / 'backups'
        self.g['CONFIG'].mkdir()

    def test_smoke_requires_exact_advisor_redirects_and_all_presentations(self):
        import urllib.error
        response = mock.MagicMock()
        response.status = 200
        response.headers.get.return_value = 'application/json; text/markdown'
        response.__enter__.return_value = response
        opened = []
        def redirect(url, **kwargs):
            opened.append(url)
            raise urllib.error.HTTPError(url, 308, 'Permanent Redirect',
                                         {'Location': '/pt/projects/advisor-radar'}, None)
        self.g['read_conf'] = mock.Mock(return_value={'SITE_URL': 'https://example.test'})
        with mock.patch('urllib.request.build_opener') as opener, mock.patch('urllib.request.urlopen', return_value=response) as fetch:
            opener.return_value.open.side_effect = redirect
            self.g['smoke']()
            self.assertEqual(opened, ['https://example.test/advisor-radar', 'https://example.test/advisor-radar/'])
            paths = [call.args[0] for call in fetch.call_args_list]
            self.assertIn('https://example.test/advisor-radar/embed/sdui', paths)
            for lang in ['en', 'pt']:
                for project in ['advisor-radar', 'fleet-pulse', 'opensource-project-intelligence', 'real-estate-intelligence', 'cybersecurity-intelligence']:
                    self.assertIn(f'https://example.test/{lang}/projects/{project}', paths)
                    self.assertIn(f'https://example.test/{lang}/projects/{project}/index.md', paths)

    def test_smoke_rejects_a_redirect_that_masks_a_missing_presentation(self):
        import urllib.error
        self.g['read_conf'] = mock.Mock(return_value={'SITE_URL': 'https://example.test'})
        with mock.patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect = urllib.error.HTTPError('https://example.test/advisor-radar', 308, 'Redirect', {'Location': '/advisor-radar/'}, None)
            with self.assertRaisesRegex(RuntimeError, 'Unexpected presentation redirect'):
                self.g['smoke']()

    def test_initialization_never_replaces_credentials_for_existing_volumes(self):
        self.g['run'] = mock.Mock(return_value='portfolio-infra_postgres_data')
        with self.assertRaisesRegex(RuntimeError, 'Recover'):
            self.g['init']()
        self.assertFalse((self.g['CONFIG'] / 'infra.conf').exists())

    def test_initialization_is_repeatable_and_credentials_are_private(self):
        self.g['run'] = mock.Mock(side_effect=['', '/var/lib/docker'])
        self.g['init']()
        first = self.g['read_conf']('infra')
        self.g['run'].reset_mock()
        self.g['init']()
        self.assertEqual(self.g['read_conf']('infra'), first)
        self.g['run'].assert_not_called()
        for path in self.g['CONFIG'].glob('*.conf'):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        fleet = self.g['read_conf']('fleet-pulse')
        self.assertNotIn('POSTGRES_PASSWORD', fleet)

    def test_backup_failure_resumes_only_previously_running_writers(self):
        calls = []
        def compose(app, *args, **kwargs):
            calls.append((app, args))
            if args[:1] == ('ps',):
                return 'app' if app == 'fleet-pulse' else 'bff\ntriage'
            if args[:1] == ('exec',):
                raise RuntimeError('dump failed')
            return ''
        self.g['compose'] = compose
        with self.assertRaisesRegex(RuntimeError, 'dump failed'):
            self.g['backup']()
        self.assertIn(('fleet-pulse', ('start', 'app')), calls)
        self.assertIn(('advisor-radar', ('start', 'bff', 'triage')), calls)
        self.assertFalse(list(self.g['BACKUPS'].glob('*/COMPLETE')))

    def test_backup_skips_absent_shared_databases(self):
        dumped = []
        def compose(app, *args, **kwargs):
            if 'pg_dump' in args:
                dumped.append(args[-1])
            return ''
        self.g['compose'] = compose
        self.g['sql'] = mock.Mock(side_effect=lambda q, *a: '1' if "'baliza'" in q else '')
        self.g['backup']()
        self.assertIn('baliza', dumped)
        self.assertNotIn('keycloak', dumped)

    def test_failed_migration_leaves_changed_application_stopped(self):
        self.g['write_conf']('advisor-radar', {'IMAGE_TAG': 'old'})
        self.g['run'] = mock.Mock(return_value='revision')
        self.g['backup'] = mock.Mock()
        calls = []
        def compose(app, *args, **kwargs):
            calls.append((app, args))
            if args[:1] == ('ps',):
                return 'bff\nadvisory'
            if args[:1] == ('run',):
                raise RuntimeError('migration failed')
            return ''
        self.g['compose'] = compose
        with self.assertRaisesRegex(RuntimeError, 'migration failed'):
            self.g['deploy']('advisor-radar')
        self.assertFalse(any(args[0] == 'start' for _, args in calls))
        self.assertFalse(any(app == 'fleet-pulse' for app, _ in calls))
        self.assertEqual(self.g['read_conf']('advisor-radar')['IMAGE_TAG'], 'old')

    def test_existing_advisor_data_is_not_reseeded(self):
        self.g['write_conf']('advisor-radar', {'IMAGE_TAG': 'old'})
        self.g['run'] = mock.Mock(return_value='revision')
        self.g['backup'] = mock.Mock()
        self.g['sql'] = mock.Mock(return_value='ready')
        compose = mock.Mock(return_value='')
        self.g['compose'] = compose
        self.g['deploy']('advisor-radar')
        calls = [call.args for call in compose.call_args_list]
        self.assertTrue(any('migrate' in call for call in calls))
        self.assertFalse(any('seed' in call for call in calls))
        self.assertEqual(self.g['read_conf']('advisor-radar')['PREVIOUS_IMAGE_TAG'], 'old')

    def test_reseed_runs_the_seed_with_writers_stopped_and_resumes_them(self):
        self.g['write_conf']('advisor-radar', {'IMAGE_TAG': 'current'})
        calls = []
        def compose(app, *args, **kwargs):
            calls.append((app, args))
            return 'bff\ncases' if args[:1] == ('ps',) else ''
        self.g['compose'] = compose
        self.g['reseed']('advisor-radar')
        steps = [args[0] for _, args in calls]
        self.assertEqual(steps, ['ps', 'stop', 'run', 'start'])
        self.assertEqual(calls[2][1][-2:], ('/app/bin/db', 'seed'))
        self.assertEqual(calls[3], ('advisor-radar', ('start', 'bff', 'cases')))

    def test_failed_reseed_resumes_the_writers_it_stopped(self):
        self.g['write_conf']('advisor-radar', {'IMAGE_TAG': 'current'})
        calls = []
        def compose(app, *args, **kwargs):
            calls.append((app, args))
            if args[:1] == ('run',):
                raise RuntimeError('seed failed')
            return 'bff' if args[:1] == ('ps',) else ''
        self.g['compose'] = compose
        with self.assertRaisesRegex(RuntimeError, 'seed failed'):
            self.g['reseed']('advisor-radar')
        self.assertIn(('advisor-radar', ('start', 'bff')), calls)

    def test_reseed_refuses_other_applications_and_undeployed_advisor(self):
        compose = mock.Mock(return_value='')
        self.g['compose'] = compose
        with self.assertRaisesRegex(RuntimeError, 'Only advisor-radar'):
            self.g['reseed']('fleet-pulse')
        self.g['write_conf']('advisor-radar', {'IMAGE_TAG': 'unbuilt'})
        with self.assertRaisesRegex(RuntimeError, 'not deployed'):
            self.g['reseed']('advisor-radar')
        compose.assert_not_called()

    def test_interrupted_provisioning_keeps_empty_advisor_databases_seedable(self):
        conf = dict.fromkeys(['FLEET_DB_PASSWORD', 'ACCOUNT_SIM_DB_PASSWORD', 'ADVISORY_DB_PASSWORD',
                              'TRIAGE_DB_PASSWORD', 'CASES_DB_PASSWORD', 'ADVISOR_BROKER_PASSWORD',
                              'ADVISOR_ELASTIC_PASSWORD'], 'a' * 48)
        self.g['read_conf'] = mock.Mock(return_value=conf)
        queries = []
        def sql(query, db='postgres'):
            queries.append(query)
            if 'FROM pg_roles' in query or 'FROM pg_database' in query:
                return '1'
            if 'FROM pg_tables' in query:
                return '0'
            return ''
        self.g['sql'] = sql
        self.g['compose'] = mock.Mock()
        self.g['elastic_request'] = mock.Mock()
        self.g['provision']()
        self.assertTrue(any("VALUES ('advisor-radar','new')" in query for query in queries))

    def test_restore_refuses_to_overwrite_live_tables(self):
        folder = Path(self.temp.name) / 'backup'
        folder.mkdir()
        (folder / 'COMPLETE').touch()
        self.g['sql'] = mock.Mock(return_value='12')
        self.g['compose'] = mock.Mock()
        with self.assertRaisesRegex(RuntimeError, 'not empty'):
            self.g['restore'](folder)
        self.g['compose'].assert_not_called()

    def test_rollback_requires_an_actual_previous_image(self):
        self.g['write_conf']('landing', {'IMAGE_TAG': 'current', 'PREVIOUS_IMAGE_TAG': 'unbuilt'})
        with self.assertRaisesRegex(RuntimeError, 'No previous image'):
            self.g['deploy']('landing', rollback=True)
        self.assertEqual(self.g['read_conf']('landing')['IMAGE_TAG'], 'current')

    def test_real_estate_configuration_is_repeatable_and_does_not_join_global_startup(self):
        self.g['write_conf']('infra', {'POSTGRES_PASSWORD': 'existing-shared'})
        self.g['run'] = mock.Mock(return_value='')
        self.g['rei_config']()
        first = self.g['read_conf']('real-estate-intelligence')
        self.g['rei_config']()
        self.assertEqual(self.g['read_conf']('real-estate-intelligence'), first)
        self.assertEqual(self.g['read_conf']('infra')['POSTGRES_PASSWORD'], 'existing-shared')
        self.assertNotIn('REI_POSTGRES_PASSWORD', self.g['read_conf']('infra'))
        self.assertIn('@portfolio-postgres:5432/real_estate_intelligence', first['DATABASE_URL'])
        self.assertNotIn('real-estate-intelligence', self.g['APPS'])
        self.assertIn('postgres', self.g['REI_SERVICES'])
        self.assertNotIn('rei-postgres', self.g['REI_SERVICES'])
        self.assertNotIn('elasticsearch', self.g['REI_SERVICES'])
        self.assertEqual(len(__import__('base64').b64decode(first['SNAPSHOT_ENCRYPTION_KEY_BASE64'])), 32)

    def test_real_estate_configuration_refuses_to_replace_existing_volume_keys(self):
        self.g['write_conf']('infra', {'POSTGRES_PASSWORD': 'existing-shared'})
        self.g['run'] = mock.Mock(return_value='portfolio-infra_rei_storage_data')
        with self.assertRaisesRegex(RuntimeError, 'recover protected configuration'):
            self.g['rei_config']()
        self.assertFalse((self.g['CONFIG'] / 'real-estate-intelligence.conf').exists())

    def test_real_estate_provisioning_uses_the_shared_server_with_byte_order_collation(self):
        self.g['read_conf'] = mock.Mock(return_value={'REI_DATABASE_PASSWORD': 'a' * 48, 'REI_BROKER_PASSWORD': 'b' * 48,
                                                      'REI_STORAGE_PASSWORD': 'c' * 48, 'OBJECT_STORE_SECRET_ACCESS_KEY': 'd' * 48})
        self.g['sql'] = mock.Mock(return_value='')
        self.g['compose'] = mock.Mock(return_value='')
        self.g['rei_provision']()
        queries = [call.args[0] for call in self.g['sql'].call_args_list]
        self.assertIn("CREATE DATABASE real_estate_intelligence OWNER rei_app TEMPLATE template0 LOCALE 'C.UTF-8';", queries)
        self.assertTrue(any(query.startswith('CREATE ROLE rei_app LOGIN') for query in queries))
        self.assertFalse(any('rei-postgres' in call.args for call in self.g['compose'].call_args_list))

    def test_real_estate_pause_never_stops_other_project_writers(self):
        calls = []
        def compose(app, *args, **kwargs):
            calls.append((app, args))
            return 'api\nworker' if args[0] == 'ps' else ''
        self.g['compose'] = compose
        with self.g['pause_writers'](['real-estate-intelligence']):
            pass
        self.assertEqual({app for app, _ in calls}, {'real-estate-intelligence'})
        self.assertIn(('real-estate-intelligence', ('stop', '-t', '20', 'api', 'worker')), calls)

    def test_real_estate_broker_backlog_rejects_before_any_dump(self):
        self.g['read_conf'] = mock.Mock(return_value={'RABBITMQ_URL': 'amqp://portfolio-rabbitmq/real-estate-intelligence'})
        for field in ['messages_ready', 'messages_unacknowledged']:
            with self.subTest(field=field):
                queues = [{'name': 'owned.main', 'messages_ready': 0, 'messages_unacknowledged': 0},
                          {'name': 'owned.retry.dead-letter', 'messages_ready': 0, 'messages_unacknowledged': 0}]
                queues[1][field] = 1
                compose = mock.Mock(side_effect=lambda app, *args, **kwargs: json.dumps(queues) if 'rabbitmqctl' in args else '')
                self.g['compose'] = compose
                with self.assertRaisesRegex(RuntimeError, 'backlog.*Drain owned work'):
                    self.g['rei_backup']()
                self.assertFalse(any('pg_dump' in call.args or 'pg_dumpall' in call.args for call in compose.call_args_list))
                self.assertFalse(list(self.g['BACKUPS'].glob('*/COMPLETE')))
                self.assertFalse(list(self.g['BACKUPS'].glob('*/database.dump')))

    def test_real_estate_invalid_broker_observation_rejects_before_any_dump(self):
        self.g['read_conf'] = mock.Mock(return_value={'RABBITMQ_URL': 'amqp://portfolio-rabbitmq/real-estate-intelligence'})
        observations = ['', '{}', '[{"name":"owned"}]',
            '[{"name":"owned","messages_ready":"0","messages_unacknowledged":0}]',
            '[{"name":"owned","messages_ready":false,"messages_unacknowledged":0}]',
            '[{"name":"owned","messages_ready":-1,"messages_unacknowledged":0}]',
            subprocess.CalledProcessError(1, ['rabbitmqctl'])]
        for observation in observations:
            with self.subTest(observation=observation):
                def observe(app, *args, **kwargs):
                    if 'rabbitmqctl' in args:
                        if isinstance(observation, Exception):
                            raise observation
                        return observation
                    return ''
                compose = mock.Mock(side_effect=observe)
                self.g['compose'] = compose
                with self.assertRaisesRegex(RuntimeError, 'Cannot verify.*backup refused'):
                    self.g['rei_backup']()
                self.assertFalse(any('pg_dump' in call.args or 'pg_dumpall' in call.args for call in compose.call_args_list))
                self.assertFalse(list(self.g['BACKUPS'].glob('*/COMPLETE')))

    def test_real_estate_drained_broker_allows_complete_backup_after_writer_stop(self):
        self.g['read_conf'] = mock.Mock(return_value={'RABBITMQ_URL': 'amqp://portfolio-rabbitmq/real-estate-intelligence-recovery-check'})
        calls = []
        def compose(app, *args, **kwargs):
            calls.append((app, args))
            if 'rabbitmqctl' in args:
                return '[{"name":"owned.retry","messages_ready":0,"messages_unacknowledged":0}]'
            if app == 'real-estate-intelligence' and args[:3] == ('ps', '--status', 'running'):
                return 'api\nworker'
            if args[:3] == ('ps', '-a', '-q'):
                return 'owned-storage' if 'rei-storage' in args else ''
            if kwargs.get('output'):
                kwargs['output'].write(b'controlled backup')
            return ''
        def run(args, **kwargs):
            if kwargs.get('output'):
                kwargs['output'].write(b'controlled archive')
            return ''
        self.g['compose'], self.g['run'] = compose, run
        self.g['sql'] = mock.Mock(return_value='1')
        result = self.g['rei_backup']()
        self.assertTrue((result / 'COMPLETE').exists())
        stop = next(i for i, (_, args) in enumerate(calls) if args[0] == 'stop')
        broker = next(i for i, (_, args) in enumerate(calls) if 'rabbitmqctl' in args)
        dump = next(i for i, (_, args) in enumerate(calls) if 'pg_dump' in args)
        self.assertLess(stop, broker)
        self.assertLess(broker, dump)
        self.assertEqual(calls[dump][1][:5], ('exec', '-T', 'postgres', 'pg_dump', '-U'))
        self.assertEqual(calls[dump][1][5], 'portfolio_admin')
        self.assertIn('real-estate-intelligence-recovery-check', calls[broker][1])
        self.assertEqual([call for call in calls if call[1][0] == 'start'],
                         [('real-estate-intelligence', ('start', 'api', 'worker'))])

    def test_real_estate_manual_backup_never_pulls_archive_helper_or_storage(self):
        self.g['read_conf'] = mock.Mock(return_value={'REI_RELEASE_MODE': 'manual',
            'RABBITMQ_URL': 'amqp://portfolio-rabbitmq/real-estate-intelligence'})
        def compose(app, *args, **kwargs):
            if 'rabbitmqctl' in args:
                return '[]'
            if app == 'infra' and args[:3] == ('ps', '--status', 'running'):
                return 'rei-storage'
            if args[:3] == ('ps', '-a', '-q'):
                return 'owned-storage' if 'rei-storage' in args else ''
            return ''
        self.g['compose'] = mock.Mock(side_effect=compose)
        self.g['run'] = mock.Mock(return_value='')
        self.g['sql'] = mock.Mock(return_value='1')
        result = self.g['rei_backup']()
        self.assertTrue((result / 'COMPLETE').exists())
        archive = self.g['run'].call_args_list[0].args[0]
        self.assertEqual(archive[archive.index('--pull') + 1], 'never')
        storage = next(call.args for call in self.g['compose'].call_args_list if call.args[1] == 'up')
        self.assertEqual(storage[storage.index('--pull') + 1], 'never')

    def test_real_estate_failed_restore_never_marks_backup_complete(self):
        self.g['read_conf'] = mock.Mock(return_value={'RABBITMQ_URL': 'amqp://portfolio-rabbitmq/real-estate-intelligence'})
        self.g['compose'] = mock.Mock(return_value='')
        def sql(query, db='postgres'):
            if query.startswith('CREATE DATABASE'):
                return ''
            if query.startswith('DROP DATABASE'):
                return ''
            return '1'
        self.g['sql'] = sql
        self.g['compose'].side_effect = lambda app, *args, **kwargs: (_ for _ in ()).throw(RuntimeError('restore rejected')) if 'pg_restore' in args else ('[]' if 'rabbitmqctl' in args else '')
        with self.assertRaisesRegex(RuntimeError, 'restore rejected'):
            self.g['rei_backup']()
        self.assertFalse(list(self.g['BACKUPS'].glob('*/COMPLETE')))

    def test_real_estate_failed_archive_resumes_only_dedicated_storage_without_complete_marker(self):
        self.g['read_conf'] = mock.Mock(return_value={'RABBITMQ_URL': 'amqp://portfolio-rabbitmq/real-estate-intelligence'})
        calls = []
        def compose(app, *args, **kwargs):
            calls.append((app, args))
            if 'rabbitmqctl' in args:
                return '[]'
            if app == 'infra' and args[:3] == ('ps', '--status', 'running'):
                return 'rei-storage'
            if app == 'infra' and args[:3] == ('ps', '-a', '-q'):
                return 'owned-storage'
            return ''
        self.g['compose'] = compose
        self.g['sql'] = mock.Mock(return_value='1')
        self.g['run'] = mock.Mock(side_effect=RuntimeError('archive failed'))
        with self.assertRaisesRegex(RuntimeError, 'archive failed'):
            self.g['rei_backup']()
        self.assertFalse(list(self.g['BACKUPS'].glob('*/COMPLETE')))
        self.assertIn(('infra', ('stop', 'rei-storage')), calls)
        self.assertIn(('infra', ('up', '-d', '--no-deps', '--no-recreate', '--wait', '--wait-timeout', '240', 'rei-storage')), calls)
        self.assertFalse(any(app not in ['infra', 'real-estate-intelligence'] for app, _ in calls))

    def test_real_estate_failed_migration_retains_stopped_writers_and_never_reloads_proxy(self):
        self.g['read_conf'] = mock.Mock(return_value={'REI_RELEASE_COMMIT': 'a' * 40,
            'REI_IMAGE_REPOSITORY': 'ghcr.io/owned/rei', **{f'REI_{image}_DIGEST': 'b' * 64 for image in ['MIGRATE', 'API', 'WORKER', 'AI', 'WEB']}})
        self.g['run'] = mock.Mock(return_value='a' * 40)
        self.g['rei_backup'] = mock.Mock(return_value=Path('/safe/backup'))
        calls = []
        def compose(app, *args, **kwargs):
            calls.append((app, args))
            if args[0] == 'ps':
                return 'api\nworker'
            if args[0] == 'run':
                raise RuntimeError('migration rejected')
            return ''
        self.g['compose'] = compose
        with self.assertRaisesRegex(RuntimeError, 'migration rejected'):
            self.g['rei_deploy']()
        self.assertFalse(any(args[0] in ['start', 'up'] for _, args in calls))
        self.assertEqual({app for app, _ in calls}, {'real-estate-intelligence'})
        self.g['rei_backup'].assert_called_once()

    def manual_release(self):
        return {'REI_RELEASE_MODE': 'manual', 'REI_RELEASE_COMMIT': 'a' * 40,
                'REI_IMAGE_REPOSITORY': 'ghcr.io/owned/rei',
                **{f'REI_{image}_DIGEST': str(index) * 64 for index, image in
                   enumerate(['MIGRATE', 'API', 'WORKER', 'AI', 'WEB'], 1)}}

    def test_real_estate_compose_uses_protected_manual_selection_and_identities(self):
        conf = self.manual_release()
        self.g['write_conf']('real-estate-intelligence', conf)
        self.g['run'] = mock.Mock(return_value='')
        with mock.patch.dict('os.environ', {'REI_RELEASE_MODE': 'registry', 'REI_API_DIGEST': 'ambient'}):
            self.g['compose']('real-estate-intelligence', 'config', '--quiet')
        call = self.g['run'].call_args
        files = [str(value) for value in call.args[0]]
        self.assertIn('compose.production.manual.yaml', ' '.join(files))
        self.assertLess(files.index(str(self.g['APPS_DIR'] / 'real-estate-intelligence/compose.production.yaml')),
                        files.index(str(self.g['APPS_DIR'] / 'real-estate-intelligence/compose.production.manual.yaml')))
        self.assertEqual(call.kwargs['env']['REI_RELEASE_MODE'], 'manual')
        self.assertEqual(call.kwargs['env']['REI_API_DIGEST'], conf['REI_API_DIGEST'])
        self.assertEqual(call.kwargs['env']['COMPOSE_DISABLE_ENV_FILE'], '1')

    def test_real_estate_registry_remains_default_without_manual_override(self):
        conf = self.manual_release()
        del conf['REI_RELEASE_MODE']
        self.g['write_conf']('real-estate-intelligence', conf)
        self.g['run'] = mock.Mock(return_value='a' * 40)
        self.g['compose']('real-estate-intelligence', 'config', '--quiet')
        self.assertNotIn('compose.production.manual.yaml', ' '.join(map(str, self.g['run'].call_args.args[0])))
        self.g['compose'] = mock.Mock(return_value='')
        self.g['rei_backup'] = mock.Mock(return_value=Path('/safe/backup'))
        self.g['rei_deploy']()
        self.assertIn(mock.call('real-estate-intelligence', 'pull'), self.g['compose'].call_args_list)
        self.assertTrue(all('@sha256:' in call.args[0][-1] for call in self.g['run'].call_args_list[1:]))

    def test_real_estate_manual_deployment_validates_all_images_without_pull_before_backup(self):
        conf = self.manual_release()
        self.g['read_conf'] = mock.Mock(return_value=conf)
        calls = []
        def inspect(args, **kwargs):
            calls.append(('inspect', args[-1]))
            return json.dumps({'id': args[-1], 'revision': conf['REI_RELEASE_COMMIT']})
        self.g['run'] = mock.Mock(side_effect=inspect)
        self.g['compose'] = mock.Mock(return_value='')
        self.g['rei_backup'] = mock.Mock(side_effect=lambda: calls.append(('backup', '')) or Path('/safe/backup'))
        self.g['rei_deploy']()
        self.assertEqual(calls[:5], [('inspect', 'sha256:' + str(index) * 64) for index in range(1, 6)])
        self.assertEqual(calls[5][0], 'backup')
        arguments = [call.args[1:] for call in self.g['compose'].call_args_list]
        self.assertFalse(any(args[0] == 'pull' for args in arguments))
        for args in arguments:
            if args[0] in ['run', 'up']:
                self.assertEqual(args[args.index('--pull') + 1], 'never')
        self.assertTrue(any('migrations' in args for args in arguments))

    def test_real_estate_successful_redeployment_does_not_restart_replaced_writers(self):
        self.g['read_conf'] = mock.Mock(return_value=self.manual_release())
        self.g['run'] = mock.Mock(side_effect=lambda args, **kwargs: json.dumps({'id': args[-1], 'revision': 'a' * 40}))
        self.g['rei_backup'] = mock.Mock(return_value=Path('/safe/backup'))
        self.g['compose'] = mock.Mock(side_effect=lambda app, *args, **kwargs: 'api\nworker' if args[0] == 'ps' else '')
        self.g['rei_deploy']()
        calls = self.g['compose'].call_args_list
        self.assertIn(mock.call('real-estate-intelligence', 'stop', '-t', '20', 'api', 'worker'), calls)
        self.assertIn(mock.call('real-estate-intelligence', 'up', '-d', '--no-build', '--no-deps',
            '--pull', 'never', '--wait', '--wait-timeout', '240', 'api', 'worker', 'ai', 'web'), calls)
        self.assertFalse(any(call.args[1] == 'start' for call in calls))
        self.assertEqual({call.args[0] for call in calls}, {'real-estate-intelligence'})
        self.g['rei_backup'].assert_called_once()

    def test_real_estate_invalid_release_configuration_rejects_before_commands(self):
        changes = [{'REI_RELEASE_MODE': value} for value in ['', 'other', 'MANUAL']]
        changes += [{'REI_RELEASE_COMMIT': value} for value in ['', 'a' * 12]]
        changes += [{f'REI_{image}_DIGEST': value} for image in ['MIGRATE', 'API', 'WORKER', 'AI', 'WEB']
                    for value in ['', 'sha256:' + 'b' * 64, 'b' * 63]]
        for change in changes:
            with self.subTest(change=change):
                self.g['read_conf'] = mock.Mock(return_value={**self.manual_release(), **change})
                self.g['compose'], self.g['run'], self.g['rei_backup'] = mock.Mock(), mock.Mock(), mock.Mock()
                with self.assertRaises(RuntimeError):
                    self.g['rei_deploy']()
                self.g['compose'].assert_not_called()
                self.g['run'].assert_not_called()
                self.g['rei_backup'].assert_not_called()

    def test_real_estate_missing_or_mismatched_manual_image_rejects_before_writers_or_backup(self):
        for index in range(1, 6):
            for observed in [subprocess.CalledProcessError(1, ['docker', 'image', 'inspect']),
                             '{}', 'invalid JSON', '[]',
                             json.dumps({'id': 'sha256:' + 'f' * 64, 'revision': 'a' * 40}),
                             json.dumps({'id': 'sha256:' + str(index) * 64, 'revision': 'b' * 40})]:
                with self.subTest(index=index, observed=observed):
                    self.g['read_conf'] = mock.Mock(return_value=self.manual_release())
                    prior = [json.dumps({'id': 'sha256:' + str(i) * 64, 'revision': 'a' * 40}) for i in range(1, index)]
                    self.g['run'] = mock.Mock(side_effect=[*prior, observed])
                    self.g['compose'], self.g['rei_backup'] = mock.Mock(), mock.Mock()
                    with self.assertRaises(RuntimeError):
                        self.g['rei_deploy']()
                    self.g['compose'].assert_called_once_with('real-estate-intelligence', 'config', '--quiet')
                    self.g['rei_backup'].assert_not_called()

    def test_real_estate_manual_migration_failure_retains_stopped_writers(self):
        self.g['read_conf'] = mock.Mock(return_value=self.manual_release())
        self.g['run'] = mock.Mock(side_effect=lambda args, **kwargs: json.dumps({'id': args[-1], 'revision': 'a' * 40}))
        self.g['rei_backup'] = mock.Mock(return_value=Path('/safe/backup'))
        def compose(app, *args, **kwargs):
            if args[0] == 'run':
                raise RuntimeError('manual migration rejected')
            return 'api\nworker' if args[0] == 'ps' else ''
        self.g['compose'] = mock.Mock(side_effect=compose)
        with self.assertRaisesRegex(RuntimeError, 'manual migration rejected'):
            self.g['rei_deploy']()
        self.assertFalse(any(call.args[1] in ['start', 'up'] for call in self.g['compose'].call_args_list))
        self.assertIn(mock.call('real-estate-intelligence', 'stop', '-t', '20', 'api', 'worker'), self.g['compose'].call_args_list)
        self.assertIn(mock.call('real-estate-intelligence', 'stop', 'api', 'worker'), self.g['compose'].call_args_list)
        self.g['rei_backup'].assert_called_once()

    def test_real_estate_proxy_never_reloads_invalid_candidate(self):
        self.g['compose'] = mock.Mock(side_effect=RuntimeError('invalid Caddy configuration'))
        with self.assertRaisesRegex(RuntimeError, 'invalid Caddy'):
            self.g['rei_proxy']()
        self.assertEqual(self.g['compose'].call_count, 1)

    def test_real_estate_proxy_rejects_unhealthy_application_before_reload(self):
        self.g['compose'] = mock.Mock(side_effect=['', 'owned-api'])
        self.g['run'] = mock.Mock(return_value='unhealthy')
        with self.assertRaisesRegex(RuntimeError, 'must be healthy'):
            self.g['rei_proxy']()
        self.assertFalse(any('reload' in call.args for call in self.g['compose'].call_args_list))

    def test_real_estate_proxy_reloads_only_after_all_four_service_health_receipts(self):
        self.g['compose'] = mock.Mock(side_effect=['', 'api-id', 'worker-id', 'ai-id', 'web-id', ''])
        self.g['run'] = mock.Mock(return_value='healthy')
        self.g['rei_proxy']()
        self.assertEqual(self.g['run'].call_count, 4)
        self.assertIn('reload', self.g['compose'].call_args_list[-1].args)

    def test_keycloak_configuration_is_private_and_never_rotated(self):
        self.g['sql'] = mock.Mock(return_value='')
        self.g['keycloak_config']()
        first = self.g['read_conf']('keycloak')
        self.assertEqual((self.g['CONFIG'] / 'keycloak.conf').stat().st_mode & 0o777, 0o600)
        self.assertEqual(first['IMAGE_TAG'], 'unbuilt')
        self.g['keycloak_config']()
        self.assertEqual(self.g['read_conf']('keycloak'), first)

    def test_keycloak_configuration_refuses_existing_database_without_credentials(self):
        self.g['sql'] = mock.Mock(return_value='1')
        with self.assertRaisesRegex(RuntimeError, 'recover keycloak.conf'):
            self.g['keycloak_config']()
        self.assertFalse((self.g['CONFIG'] / 'keycloak.conf').exists())

    def test_keycloak_first_deployment_skips_backup_and_records_previous(self):
        self.g['sql'] = mock.Mock(return_value='')
        self.g['keycloak_config']()
        self.g['run'] = mock.Mock(return_value='abc123def456')
        self.g['compose'] = mock.Mock(return_value='')
        self.g['keycloak_backup'] = mock.Mock()
        self.g['keycloak_deploy']()
        self.g['keycloak_backup'].assert_not_called()
        conf = self.g['read_conf']('keycloak')
        self.assertTrue(conf['IMAGE_TAG'].startswith('abc123def456-'))
        self.assertEqual(conf['PREVIOUS_IMAGE_TAG'], 'unbuilt')

    def test_keycloak_failed_activation_restores_previous_image(self):
        self.g['sql'] = mock.Mock(return_value='')
        self.g['keycloak_config']()
        conf = dict(self.g['read_conf']('keycloak'), IMAGE_TAG='old')
        self.g['write_conf']('keycloak', conf)
        self.g['run'] = mock.Mock(return_value='abc123def456')
        self.g['keycloak_backup'] = mock.Mock()
        tags = []
        def compose(app, *args, **kwargs):
            if args[:1] == ('up',):
                tags.append(self.g['read_conf']('keycloak')['IMAGE_TAG'])
                if len(tags) == 1:
                    raise RuntimeError('unhealthy')
            return ''
        self.g['compose'] = compose
        with self.assertRaisesRegex(RuntimeError, 'unhealthy'):
            self.g['keycloak_deploy']()
        self.g['keycloak_backup'].assert_called_once()
        self.assertEqual(tags[1], 'old')
        self.assertEqual(self.g['read_conf']('keycloak'), conf)

    def test_keycloak_proxy_rejects_unhealthy_service_before_reload(self):
        self.g['compose'] = mock.Mock(side_effect=['', 'keycloak-id'])
        self.g['run'] = mock.Mock(return_value='starting')
        with self.assertRaisesRegex(RuntimeError, 'healthy'):
            self.g['keycloak_proxy']()
        self.assertFalse(any('reload' in call.args for call in self.g['compose'].call_args_list))

    def test_global_backup_includes_shared_databases_when_present(self):
        dumped, scoped = [], []
        def compose(app, *args, **kwargs):
            if args[:1] == ('ps',):
                return ''
            if 'pg_dump' in args:
                dumped.append(args[-1])
                if args[-1] == 'postgres':
                    scoped.append([arg for arg in args if arg.startswith('--table')])
            return ''
        self.g['compose'] = compose
        self.g['sql'] = mock.Mock(return_value='1')
        self.g['backup']()
        self.assertEqual(dumped[-2:], ['keycloak', 'baliza'])
        self.assertEqual(scoped, [['--table=public.portfolio_bootstrap']])


if __name__ == '__main__':
    unittest.main()
