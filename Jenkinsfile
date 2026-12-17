// HelpDesk CI/CD pipeline: GitHub webhook -> Jenkins -> Docker -> Selenium -> blue-green deploy -> Slack.
// Create a *Multibranch Pipeline* job pointing at this repo: pull requests get tests + a preview,
// the main branch also pushes the image and deploys.

def slack(String color, String text) {
    // A Slack outage must never fail the build.
    try {
        slackSend(channel: env.SLACK_CHANNEL ?: '#ci-cd', color: color, tokenCredentialId: 'slack-token',
                  message: "${text}\n${env.JOB_NAME} #${env.BUILD_NUMBER} <${env.BUILD_URL}|open build>")
    } catch (err) {
        echo "Slack notification skipped: ${err.message}"
    }
}

pipeline {
    agent any

    options {
        timestamps()
        disableConcurrentBuilds()
        timeout(time: 30, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '20'))
    }

    triggers { githubPush() }   // the GitHub webhook starts every build; nobody clicks "Build now"

    environment {
        IMAGE_NAME           = 'deekshahemanth/helpdesk'            // <- change to your Docker Hub repo
        TEST_IMAGE           = "helpdesk:test-${BUILD_NUMBER}"
        COMPOSE_PROJECT_NAME = "helpdesk-ci-${BUILD_NUMBER}"
        COMPOSE_FILE         = 'docker-compose.test.yml'
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
                script {
                    env.SHORT_SHA  = sh(returnStdout: true, script: 'git rev-parse --short=7 HEAD').trim()
                    env.IMAGE_TAG  = "${env.BUILD_NUMBER}-${env.SHORT_SHA}"
                    env.IMAGE      = "${env.IMAGE_NAME}:${env.IMAGE_TAG}"
                    def subject    = sh(returnStdout: true, script: 'git log -1 --pretty=%s').trim()
                    slack('#FFC107', ":hourglass_flowing_sand: *Started* `${env.SHORT_SHA}` ${subject}")
                }
            }
        }

        stage('Build test image') {
            steps { sh 'docker build --target test -t "$TEST_IMAGE" .' }
        }

        stage('Quality gates') {
            parallel {
                stage('Lint') {
                    steps { sh 'docker run --rm "$TEST_IMAGE" flake8 app tests' }
                }
                stage('Unit tests') {
                    steps { sh 'docker run --rm "$TEST_IMAGE" python -m pytest tests/unit -q' }
                }
            }
            post { success { script { slack('good', ':white_check_mark: Lint and unit tests passed') } } }
        }

        stage('Build image') {
            steps { sh 'docker build --target runtime -t "$IMAGE" -t "$IMAGE_NAME:latest" .' }
        }

        stage('Security scan') {
            steps {
                // Fails the build on fixable CRITICAL vulnerabilities in the image.
                sh '''
                  docker run --rm \
                    -v /var/run/docker.sock:/var/run/docker.sock \
                    -v trivy-cache:/root/.cache/ \
                    aquasec/trivy:0.57.0 image --exit-code 1 --severity CRITICAL \
                    --ignore-unfixed --no-progress "$IMAGE"
                '''
            }
            post { success { script { slack('good', ':shield: Trivy scan clean') } } }
        }

        stage('Selenium UI tests') {
            steps {
                sh '''
                  mkdir -p reports
                  IMAGE="$IMAGE" TEST_IMAGE="$TEST_IMAGE" \
                    docker compose up --abort-on-container-exit --exit-code-from tests
                '''
            }
            post {
                always {
                    sh '''
                      docker compose cp tests:/srv/reports/. reports/ || true
                      docker compose down -v --remove-orphans || true
                    '''
                    archiveArtifacts artifacts: 'reports/**', allowEmptyArchive: true
                    junit testResults: 'reports/selenium.xml', allowEmptyResults: true
                    publishHTML(target: [reportDir: 'reports', reportFiles: 'report.html',
                                         reportName: 'Selenium report', keepAll: true,
                                         allowMissing: true, alwaysLinkToLastBuild: true])
                }
                success { script { slack('good', ':white_check_mark: Selenium UI tests passed') } }
            }
        }

        stage('PR preview') {
            when { changeRequest() }
            steps {
                withCredentials([string(credentialsId: 'github-token', variable: 'GH_TOKEN')]) {
                    sh '''
                      URL=$(./scripts/preview.sh "$IMAGE" "$CHANGE_ID" | tail -1)
                      REPO=$(echo "$CHANGE_URL" | sed -E 's#https://github.com/([^/]+/[^/]+)/pull/.*#\\1#')
                      curl -fsS -X POST \
                        -H "Authorization: Bearer $GH_TOKEN" -H "Accept: application/vnd.github+json" \
                        "https://api.github.com/repos/$REPO/issues/$CHANGE_ID/comments" \
                        -d "{\\"body\\": \\"Preview ready: $URL (build $BUILD_NUMBER, commit $SHORT_SHA). Tests passed.\\"}"
                    '''
                }
            }
        }

        stage('Push image') {
            when { branch 'main' }
            steps {
                withCredentials([usernamePassword(credentialsId: 'dockerhub',
                                                  usernameVariable: 'DH_USER', passwordVariable: 'DH_PASS')]) {
                    sh '''
                      echo "$DH_PASS" | docker login -u "$DH_USER" --password-stdin
                      docker push "$IMAGE"
                      docker push "$IMAGE_NAME:latest"
                    '''
                }
            }
        }

        stage('Deploy (blue-green)') {
            when { branch 'main' }
            steps {
                sh './scripts/deploy.sh "$IMAGE" "$BUILD_NUMBER" "$SHORT_SHA"'
                sh './scripts/cleanup_previews.sh || true'
            }
            post {
                success { script { slack('good', ":rocket: *Deployed* build ${env.IMAGE_TAG} with zero downtime") } }
                failure { script { slack('danger', ':rewind: Deploy failed its health check. Traffic stayed on the previous version.') } }
            }
        }
    }

    post {
        success { script { slack('good', ":tada: *Pipeline passed* (${env.BRANCH_NAME ?: 'n/a'})") } }
        failure { script { slack('danger', ":x: *Pipeline failed* at stage `${env.STAGE_NAME}`") } }
        cleanup { sh 'docker image rm -f "$TEST_IMAGE" || true' }
    }
}
